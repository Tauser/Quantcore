"""F3.2 smoke: flow and liquidity evidence on the audited F2.3 trade/book snapshots.

Research only. The snapshots are about one minute of real Spot and USD-M data and
the liquidation sample has two events, so the output shows the evidence is
computable, abstains when it should and matches independent totals. It says
nothing about predictive value.
"""

import argparse
import json
from collections import Counter
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from hashlib import sha256
from pathlib import Path
from tempfile import TemporaryDirectory

from audit_microstructure import observations_at

from quantcore.domain.futures import Liquidation
from quantcore.domain.microstructure import Market, MicroObservation, Trade
from quantcore.intelligence.evidence import MarketEvidence, overlapping_evidence
from quantcore.intelligence.flow_book import classify_depth, classify_resilience
from quantcore.intelligence.flow_external import (
    EXTERNAL_FLOWS,
    classify_liquidations,
    external_flow_evidence,
)
from quantcore.intelligence.flow_trades import (
    SweepConfig,
    classify_absorption,
    classify_accumulation,
    classify_flow_pressure,
    classify_spot_futures,
    classify_sweep,
)
from quantcore.intelligence.flow_window import (
    FlowWindow,
    book_window,
    coverage_watermark,
    flow_window,
)
from quantcore.market_data.book_evidence import replay_book_depth
from quantcore.market_data.futures_sqlite import SQLiteFuturesStore
from quantcore.market_data.micro_sqlite import SQLiteMicroStore
from quantcore.quantitative.derivatives_liquidations import observed_liquidations
from quantcore.quantitative.orderflow_trades import select_trades

_QUALIFIED: dict[str, Market] = {
    "a744b708f97fb3d0e5ac00fb74b7b7062094afd3c01397240b7edcb4e2d50b71": "spot",
    "c6fc647864d05d0360ae6f8e491375ae98ceb3359324a90d234209f6939c92d2": "usd-m-futures",
}
_LIQUIDATIONS = "audit-2.4 stream.sqlite"
_READ_CUTOFF = datetime.fromisoformat("2026-11-30T19:37:37Z")
_START = datetime.fromisoformat("2026-11-30T19:35:52Z")
_END = datetime.fromisoformat("2026-11-30T19:36:22Z")
# Receipts reach the store about 4 s after execution, so buckets of 2 s would always be
# stale once covered; 5 s buckets evaluated 8 s after the window end are timely.
_STEP = timedelta(seconds=5)
_LAG = timedelta(seconds=8)
_SWEEP = SweepConfig(lookback_buckets=3, confirm_buckets=1)
_TOLERANCE = Decimal("0.001")
_AS_OF = _END + _LAG
_BOOK_STEP = timedelta(milliseconds=500)
# Receipts commit in batches several seconds after observation (F2.3 smoke used 10 s).
_MAX_AGE = timedelta(seconds=10)


def _summary(evidence: MarketEvidence) -> dict[str, object]:
    return {
        "method": f"{evidence.method}/v{evidence.method_version}",
        "quality": evidence.quality,
        "state": evidence.state,
        "nature": evidence.nature,
        "measurements": {item.name: str(item.value) for item in evidence.measurements},
        "contradictions": list(evidence.contradictions),
        "fingerprint": evidence.fingerprint(),
    }


def _independent(rows: list[MicroObservation], window: FlowWindow) -> None:
    """Recompute bucket totals from raw rows visible at the cutoff."""

    for bucket in window.buckets:
        buy = sell = Decimal(0)
        for row in rows:
            data, event = row.data, row.provenance.event_at
            committed = row.provenance.committed_at
            if (
                isinstance(data, Trade)
                and event is not None
                and committed is not None
                and committed <= _AS_OF
                and bucket.open_at <= event < bucket.end_at
            ):
                if data.buyer_is_maker:
                    sell += data.quantity
                else:
                    buy += data.quantity
        if (bucket.buy_base, bucket.sell_base) != (buy, sell):
            raise ValueError("flow bucket differs from independent totals")


def _trade_window(rows: list[MicroObservation], start: datetime, end: datetime) -> FlowWindow:
    as_of = end + _LAG
    selection = select_trades(
        rows, instrument=rows[0].instrument, feed="trade", start=start, end=end, as_of=as_of
    )
    mark = coverage_watermark(rows, instrument=rows[0].instrument, as_of=as_of)
    return flow_window(selection, step=_STEP, watermark=mark)


def _walk_forward(rows: list[MicroObservation]) -> dict[str, int]:
    """Pressure on rolling 15 s windows every 5 s, each at its own cutoff."""

    states: Counter[str] = Counter()
    span = timedelta(seconds=15)
    start = _START - span
    while start + span <= _END:
        evidence = classify_flow_pressure(_trade_window(rows, start, start + span))
        states[evidence.state if evidence.quality == "valid" else evidence.quality] += 1
        start += _STEP
    return dict(sorted(states.items()))


def _market(store: SQLiteMicroStore, market: Market, symbol: str) -> dict[str, object]:
    rows = list(observations_at(store, market, symbol, _READ_CUTOFF, "trade"))
    selection = select_trades(
        rows, instrument=rows[0].instrument, feed="trade", start=_START, end=_END, as_of=_AS_OF
    )
    mark = coverage_watermark(rows, instrument=rows[0].instrument, as_of=_AS_OF)
    window = flow_window(selection, step=_STEP, watermark=mark)
    _independent(rows, window)
    again = flow_window(
        select_trades(
            list(reversed(rows)),
            instrument=rows[0].instrument,
            feed="trade",
            start=_START,
            end=_END,
            as_of=_AS_OF,
        ),
        step=_STEP,
        watermark=mark,
    )
    evidence = [
        classify_flow_pressure(window),
        classify_absorption(window),
        classify_sweep(window, _SWEEP),
        classify_accumulation(window),
    ]
    replay = [
        classify_flow_pressure(again),
        classify_absorption(again),
        classify_sweep(again, _SWEEP),
        classify_accumulation(again),
    ]
    if [item.fingerprint() for item in evidence] != [item.fingerprint() for item in replay]:
        raise ValueError("flow evidence replay differs")
    every = list(observations_at(store, market, symbol, _READ_CUTOFF))
    views = list(replay_book_depth(every, instrument=every[0].instrument, as_of=_READ_CUTOFF))
    first = min(view.observed_at for view in views).replace(microsecond=0)
    last = max(view.available_at for view in views if view.available_at is not None)
    book = book_window(
        views, start=first, step=_BOOK_STEP, as_of=last, max_age=_MAX_AGE, required=10
    )
    book_evidence = [classify_depth(book), classify_resilience(book)]
    overlaps = overlapping_evidence((*evidence, *book_evidence))
    tolerant = classify_flow_pressure(
        flow_window(selection, step=_STEP, watermark=mark, max_missing_share=_TOLERANCE)
    )
    return {
        "window": window,
        "result": {
            "trade_window": [_START.isoformat(), _END.isoformat(), str(_STEP)],
            "as_of": _AS_OF.isoformat(),
            "coverage_watermark": mark.isoformat() if mark else None,
            "buckets": len(window.buckets),
            "observed_records": window.observed_records,
            "missing_trade_ids": window.missing_ids,
            "rpi_coverage": window.rpi_coverage,
            "book_views": len(views),
            "book_samples": len(book.samples),
            "book_missing_samples": book.missing_samples,
            "book_window": [str(first), str(last), str(_BOOK_STEP)],
            "evidence": [_summary(item) for item in (*evidence, *book_evidence)],
            "overlapping_pairs": [list(pair) for pair in overlaps],
            "walk_forward_pressure": _walk_forward(rows),
            "pressure_with_missing_tolerance": {"tolerance": str(_TOLERANCE), **_summary(tolerant)},
            "independent_totals": "ok",
            "replay": "ok",
        },
    }


def _liquidations(path: Path) -> dict[str, object]:
    store = SQLiteFuturesStore(path)
    rows = store.audit_series_as_of("BTCUSDT", "liquidation", datetime.now(UTC))
    if not rows:
        raise ValueError("no liquidations in the audited stream sample")
    times = [row.event_at for row in rows if row.event_at is not None]
    start = min(times).replace(second=0, microsecond=0)
    end = max(times).replace(second=0, microsecond=0) + timedelta(minutes=1)
    committed = max(row.committed_at for row in rows if row.committed_at is not None)
    as_of = max(end, committed)
    observed = observed_liquidations(rows, start=start, end=end, as_of=as_of)
    distinct = {(row.event_at, row.data.model_dump_json()): row.data for row in rows}
    sell = sum(
        (
            item.filled_base
            for item in distinct.values()
            if isinstance(item, Liquidation) and item.order_side == "SELL"
        ),
        Decimal(0),
    )
    if (observed.sell_executed_base or Decimal(0)) != sell:
        raise ValueError("liquidation side totals differ from independent sum")
    evidence = classify_liquidations(observed)
    return {
        "window": [start.isoformat(), end.isoformat()],
        "as_of": as_of.isoformat(),
        "observed": observed.count,
        **_summary(evidence),
    }


def smoke(spot: Path, usdm: Path, liquidations: Path | None) -> dict[str, object]:
    output: dict[str, object] = {}
    with TemporaryDirectory() as work:
        stores: dict[Market, SQLiteMicroStore] = {}
        for path in (spot, usdm):
            raw = path.read_bytes()
            market = _QUALIFIED.get(sha256(raw).hexdigest())
            if market is None:
                raise ValueError(f"{path.name} is absent from the F2.3 entry audit")
            target = Path(work) / f"{market}.sqlite"
            target.write_bytes(raw)
            stores[market] = SQLiteMicroStore(target)
        if set(stores) != {"spot", "usd-m-futures"}:
            raise ValueError("one audited Spot and one audited USD-M snapshot are required")
        for symbol in ("BTCUSDT", "ETHUSDT"):
            spot_run = _market(stores["spot"], "spot", symbol)
            futures_run = _market(stores["usd-m-futures"], "usd-m-futures", symbol)
            comparison = classify_spot_futures(spot_run["window"], futures_run["window"])  # type: ignore[arg-type]
            output[symbol] = {
                "spot": spot_run["result"],
                "usd-m-futures": futures_run["result"],
                "spot_futures": _summary(comparison),
            }
        if liquidations is not None:
            raw = liquidations.read_bytes()
            copy = Path(work) / "liquidations.sqlite"
            copy.write_bytes(raw)
            output["liquidations_BTCUSDT"] = {
                "source": _LIQUIDATIONS,
                "sha256": sha256(raw).hexdigest(),
                **_liquidations(copy),
            }
        output["external_flows"] = {
            kind: external_flow_evidence(
                kind, instrument="BTC", as_of=_AS_OF, horizon=timedelta(days=1)
            ).quality
            for kind in EXTERNAL_FLOWS
        }
    return output


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--spot", type=Path, required=True)
    parser.add_argument("--usdm", type=Path, required=True)
    parser.add_argument("--liquidations", type=Path)
    args = parser.parse_args()
    print(json.dumps(smoke(args.spot, args.usdm, args.liquidations), indent=1, sort_keys=True))


if __name__ == "__main__":
    main()
