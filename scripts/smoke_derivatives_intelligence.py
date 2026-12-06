"""F3.3 smoke: derivatives evidence on a fresh USD-M collection (research_only).

Collections used for the checkpoint (Windows, project venv)::

    python -m quantcore.market_data.futures stream --symbol BTCUSDT --symbol ETHUSDT \
        --interval 5m --seconds 1200 --db .artifacts/phase3.3/usdm.sqlite
    python -m quantcore.market_data.futures history --symbol BTCUSDT --symbol ETHUSDT \
        --interval 5m --period 5m --hours 48 --snapshots --db .artifacts/phase3.3/usdm.sqlite
    python -m quantcore.market_data.futures history ... --db .artifacts/phase3.3/usdm-history.sqlite

    python scripts/smoke_derivatives_intelligence.py \
        --db .artifacts/phase3.3/usdm-history.sqlite --stream-db .artifacts/phase3.3/usdm.sqlite

REST klines fetched seconds after a close came back incomplete yet final and
conflict with the stream; the 5m evidence therefore reads a REST-only database and
the 1 s stream evidence reads the stream database at its own cutoff.
The REST history is committed in one batch after collection, so only the final
cutoff uses real commit times. The walk-forward rewrites commit times to the event
time and is labelled ``assumed_at_period_close``. Nothing here is confirmatory or
says anything about predictive value; squeeze states are compatible patterns.
"""

import argparse
import json
import sqlite3
from collections import Counter
from collections.abc import Callable, Sequence
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import cast

from quantcore.domain.futures import FuturesObservation
from quantcore.intelligence.derivatives_positioning import (
    ExtremeConfig,
    FundingConfig,
    classify_extreme,
    classify_funding,
    classify_leverage_proxy,
    classify_positioning,
    classify_premium,
    classify_price_oi,
    classify_shift,
)
from quantcore.intelligence.derivatives_stress import (
    EXPIRY_KINDS,
    SqueezeConfig,
    classify_fragility,
    classify_squeeze,
    expiry_evidence,
)
from quantcore.intelligence.derivatives_window import (
    Metric,
    MetricWindow,
    liquidation_window,
    metric_window,
    stream_coverage,
)
from quantcore.intelligence.evidence import MarketEvidence, overlapping_evidence
from quantcore.intelligence.flow_external import classify_liquidations
from quantcore.market_data.futures_sqlite import SQLiteFuturesStore
from quantcore.quantitative.derivatives_liquidations import observed_liquidations

_STEP = timedelta(minutes=5)
_SECOND = timedelta(seconds=1)
_HISTORY_STEPS = 576
_WALK_STEPS = 288
_FUNDING_AGE = timedelta(hours=8, minutes=5)
_LIQUIDATION_SQUEEZE = SqueezeConfig(lookback=3, cascade_buckets=2)
_SERIES: dict[Metric, str] = {
    "close": "ohlcv:5m:final",
    "quote_volume": "ohlcv:5m:final",
    "open_interest": "open_interest:5m",
    "funding_applied": "funding:applied:Regular",
    "funding_announced": "funding:announced:unspecified",
    "mark_price": "mark_price",
    "index_price": "index_price",
    "long_top_positions": "long_short:top_positions:5m",
    "long_global_accounts": "long_short:global_accounts:5m",
}


def _summary(evidence: MarketEvidence) -> dict[str, object]:
    return {
        "method": f"{evidence.method}/v{evidence.method_version}",
        "quality": evidence.quality,
        "state": evidence.state,
        "nature": evidence.nature,
        "inputs": [
            [
                item.series.dataset,
                item.window_start.isoformat(),
                item.window_end.isoformat(),
                item.count,
            ]
            for item in evidence.inputs
        ],
        "measurements": {item.name: str(item.value) for item in evidence.measurements},
        "contradictions": list(evidence.contradictions),
        "explanation": evidence.explanation,
        "fingerprint": evidence.fingerprint(),
    }


def _floor(moment: datetime, step: timedelta) -> datetime:
    epoch = datetime(1970, 1, 1, tzinfo=UTC)
    return epoch + (moment - epoch) // step * step


class _Rows:
    def __init__(self, store: SQLiteFuturesStore, symbol: str, as_of: datetime) -> None:
        self.symbol = symbol
        self.rows = {
            name: store.audit_series_as_of(symbol, name, as_of)
            for name in {*_SERIES.values(), "liquidation"}
        }

    def of(self, metric: Metric) -> tuple[FuturesObservation, ...]:
        return self.rows[_SERIES[metric]]

    def assumed(self) -> _Rows:
        """Rows whose commit time is rewritten to the event (walk-forward assumption)."""

        copy = object.__new__(_Rows)
        copy.symbol = self.symbol
        copy.rows = {
            name: tuple(row.model_copy(update={"committed_at": row.event_at}) for row in rows)
            for name, rows in self.rows.items()
        }
        return copy


def _grid(
    rows: _Rows, metric: Metric, as_of: datetime, required: int, *, latest: bool = False
) -> MetricWindow | None:
    observations = rows.of(metric)
    if not observations:
        return None
    end = _floor(as_of, _STEP)
    return metric_window(
        observations,
        metric=metric,
        start=end - _STEP * _HISTORY_STEPS,
        step=_STEP,
        as_of=as_of,
        required=required,
        resolution=None if latest else "5m",
        mode="latest" if latest else "event",
        max_age=_FUNDING_AGE if latest else None,
    )


def _five_minute(rows: _Rows, as_of: datetime) -> dict[str, MarketEvidence]:
    close = _grid(rows, "close", as_of, 13)
    oi = _grid(rows, "open_interest", as_of, 13)
    volume = _grid(rows, "quote_volume", as_of, 13)
    funding = _grid(rows, "funding_applied", as_of, 13, latest=True)
    top = _grid(rows, "long_top_positions", as_of, 1)
    accounts = _grid(rows, "long_global_accounts", as_of, 1)
    if close is None or oi is None or volume is None or funding is None:
        raise ValueError(f"{rows.symbol}: 5m candles, open interest and funding are required")
    result = {
        "price_oi": classify_price_oi(close, oi),
        "oi_level_extreme": classify_extreme(oi),
        "oi_change_extreme": classify_extreme(oi, ExtremeConfig(transform="change", lag=3)),
        "leverage_proxy": classify_leverage_proxy(oi, close, volume),
        "squeeze": classify_squeeze(close, oi, funding),
    }
    shift = [close, oi]
    if top is not None and accounts is not None:
        result["positioning"] = classify_positioning(top, accounts)
        result["fragility"] = classify_fragility(close, oi, funding, top)
        shift.append(top)
    else:
        result["fragility"] = classify_fragility(close, oi, funding)
    result["shift"] = classify_shift(tuple(shift))
    return result


def _stream(rows: _Rows, as_of: datetime) -> dict[str, object]:
    marks = rows.of("mark_price")
    if not marks or not rows.of("index_price") or not rows.of("funding_announced"):
        return {"status": "no complete mark-price stream in the collection"}
    first = min(row.event_at for row in marks if row.event_at is not None)
    start = first.replace(microsecond=0)
    # The 1 s evidence is evaluated just after the last stream receipt, so it is not
    # stale merely because the database was written to later.
    as_of = min(
        as_of,
        max(
            row.committed_at
            for row in marks
            if row.committed_at is not None and row.transport == "websocket"
        ),
    )

    def second(metric: Metric) -> MetricWindow:
        return metric_window(
            rows.of(metric),
            metric=metric,
            start=start,
            step=_SECOND,
            as_of=as_of,
            required=30,
            mode="latest",
            max_age=2 * _SECOND,
        )

    mark, index, announced = (
        second("mark_price"),
        second("index_price"),
        second("funding_announced"),
    )
    evidence = {
        "premium": classify_premium(mark, index),
        "funding_announced": classify_funding(announced, FundingConfig(required=30)),
    }
    resource = f"{rows.symbol.lower()}@markPrice@1s"
    coverage = stream_coverage(
        marks, resource=resource, as_of=as_of, max_gap=3 * _SECOND, lag=2 * _SECOND
    )
    liquidations = rows.rows["liquidation"]
    covered = sum((right - left for left, right, _ in coverage), timedelta(0))
    output: dict[str, object] = {
        "as_of": as_of.isoformat(),
        "mark_points": len(mark.points),
        "mark_missing": mark.missing,
        "coverage": [[item.isoformat() for item in span] for span in coverage],
        "covered_seconds": covered.total_seconds(),
        "liquidations_observed": len(liquidations),
    }
    if coverage:
        left, right, _ = coverage[-1]
        begin = _floor(left, timedelta(minutes=1)) + timedelta(minutes=1)
        end = _floor(right, timedelta(minutes=1))
        if begin < end and liquidations:
            observed = observed_liquidations(liquidations, start=begin, end=end, as_of=as_of)
            evidence["liquidations_f32"] = classify_liquidations(observed)
    pairs = overlapping_evidence(tuple(evidence.values()))
    names = list(evidence)
    output["evidence"] = {name: _summary(item) for name, item in evidence.items()}
    output["overlapping_pairs"] = [[names[a], names[b]] for a, b in pairs]
    output["_coverage"] = coverage
    return output


def _independent(rows: _Rows, evidence: MarketEvidence) -> str:
    """Recompute the price/OI changes with floats from the raw rows."""

    if evidence.quality != "valid":
        return "skipped (abstained)"
    window = {item.series.source: item for item in evidence.inputs}
    end = window["binance-usdm-klines"].window_end
    start = end - _STEP * 12

    def at(metric: Metric, moment: datetime) -> float:
        for row in rows.of(metric):
            data = row.data
            if metric == "close" and getattr(data, "end_at", None) == moment:
                return float(data.close)  # type: ignore[union-attr]
            if metric == "open_interest" and row.event_at == moment:
                return float(data.base_quantity)  # type: ignore[union-attr]
        raise ValueError(f"no {metric} at {moment}")

    price = 100 * (at("close", end) / at("close", start) - 1)
    oi = 100 * (at("open_interest", end) / at("open_interest", start) - 1)
    for name, value in (("price_change_pct", price), ("oi_change_pct", oi)):
        if abs(float(evidence.measurement(name)) - value) > 1e-9:
            raise ValueError(f"{name} differs from the independent recomputation")
    return "ok"


def _walk_forward(rows: _Rows, as_of: datetime) -> dict[str, dict[str, int]]:
    assumed = rows.assumed()
    end = _floor(as_of, _STEP)
    counters: dict[str, Counter[str]] = {}
    for k in range(_WALK_STEPS, 0, -1):
        cutoff = end - _STEP * (k - 1) + _SECOND
        for name, item in _five_minute(assumed, cutoff).items():
            if name in ("price_oi", "squeeze", "fragility"):
                key = item.state if item.quality == "valid" else f"abstain:{item.quality}"
                counters.setdefault(name, Counter())[key] += 1
    return {name: dict(sorted(counter.items())) for name, counter in counters.items()}


def _liquidation_squeeze(
    rows: _Rows,
    liquidations: Sequence[FuturesObservation],
    as_of: datetime,
    coverage: Sequence[tuple[datetime, datetime, datetime]],
) -> dict[str, object]:
    """Squeeze with the liquidation leg on 5m buckets fully inside stream coverage."""

    end = _floor(as_of, _STEP)
    window = liquidation_window(
        liquidations,
        instrument=rows.symbol,
        start=end - _STEP * _HISTORY_STEPS,
        step=_STEP,
        as_of=as_of,
        coverage=coverage,
        required=_LIQUIDATION_SQUEEZE.lookback,
    )
    close = _grid(rows, "close", as_of, 13)
    oi = _grid(rows, "open_interest", as_of, 13)
    funding = _grid(rows, "funding_applied", as_of, 13, latest=True)
    assert close and oi and funding
    summary: dict[str, object] = {
        "covered_buckets": len(window.buckets),
        "bucket_quality": window.quality,
        "bucket_note": window.note,
    }
    if window.quality != "valid":
        return {**summary, "status": "liquidation leg not covered at the 5m cutoff"}
    evidence = classify_squeeze(close, oi, funding, window, _LIQUIDATION_SQUEEZE)
    return {
        "covered_buckets": len(window.buckets),
        "bucket_quality": window.quality,
        "bucket_counts": [bucket.count for bucket in window.buckets],
        **_summary(evidence),
    }


def _applied_funding(rows: _Rows, as_of: datetime) -> MarketEvidence | None:
    observations = rows.of("funding_applied")
    if not observations:
        return None
    step = timedelta(hours=8)
    end = _floor(as_of, step)
    window = metric_window(
        observations,
        metric="funding_applied",
        start=end - step * 9,
        step=step,
        as_of=as_of,
        required=3,
        tolerance=timedelta(milliseconds=10),
    )
    return classify_funding(window)


def _run(
    store: SQLiteFuturesStore,
    stream_store: SQLiteFuturesStore,
    symbol: str,
    as_of: datetime,
    stream_as_of: datetime,
    walk: bool,
) -> dict[str, object]:
    rows = _Rows(store, symbol, as_of)
    live = _Rows(stream_store, symbol, stream_as_of)
    counts = {name: len(items) for name, items in rows.rows.items()}
    first = _five_minute(rows, as_of)
    again = _five_minute(_Rows(store, symbol, as_of), as_of)
    if [item.fingerprint() for item in first.values()] != [
        item.fingerprint() for item in again.values()
    ]:
        raise ValueError("derivatives evidence replay differs")
    stream = _stream(live, stream_as_of)
    coverage = cast(tuple[tuple[datetime, datetime, datetime], ...], stream.pop("_coverage", ()))
    result: dict[str, object] = {
        "as_of": as_of.isoformat(),
        "rows": counts,
        "evidence_5m": {name: _summary(item) for name, item in first.items()},
        "overlapping_5m": [
            [list(first)[a], list(first)[b]] for a, b in overlapping_evidence(tuple(first.values()))
        ],
        "independent_price_oi": _independent(rows, first["price_oi"]),
        "replay": "ok",
        "stream_as_of": stream_as_of.isoformat(),
        "stream_rows": {name: len(items) for name, items in live.rows.items()},
        "stream_1s": stream,
        "expiries": [
            _summary(expiry_evidence(kind, instrument=symbol, as_of=as_of, horizon=_STEP))
            for kind in EXPIRY_KINDS
        ],
    }
    funding = _applied_funding(rows, as_of)
    if funding is not None:
        result["funding_applied_8h"] = _summary(funding)
    if coverage:
        result["squeeze_with_liquidations"] = _liquidation_squeeze(
            rows, live.rows["liquidation"], as_of, coverage
        )
    if walk:
        result["walk_forward_assumed_at_period_close"] = _walk_forward(rows, as_of)
    return result


def _latest_commit(path: Path) -> datetime:
    with sqlite3.connect(path) as db:
        values = [
            db.execute(f"SELECT max(committed_at) FROM {table}").fetchone()[0]
            for table in ("futures_series_v1", "futures_liquidations_v1")
        ]
    return max(datetime.fromisoformat(value) for value in values if value)


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--db", type=Path, required=True)
    parser.add_argument("--stream-db", type=Path, help="stream database (default: --db)")
    parser.add_argument("--symbol", action="append", default=None)
    parser.add_argument("--as-of", help="cutoff; default: the latest commit in the database")
    parser.add_argument("--no-walk-forward", action="store_true")
    parser.add_argument("--out", type=Path)
    args = parser.parse_args(argv)
    as_of = datetime.fromisoformat(args.as_of) if args.as_of else _latest_commit(args.db)
    store = SQLiteFuturesStore(args.db)
    stream_path = args.stream_db or args.db
    stream_store = SQLiteFuturesStore(stream_path)
    stream_as_of = as_of if args.stream_db is None else _latest_commit(stream_path)
    output = {
        "status": "research_only (ADR 0008); not confirmatory, no predictive claim",
        "as_of": as_of.isoformat(),
        "symbols": {
            symbol: _run(
                store,
                stream_store,
                symbol,
                as_of,
                stream_as_of,
                not args.no_walk_forward,
            )
            for symbol in args.symbol or ["BTCUSDT", "ETHUSDT"]
        },
    }
    text = json.dumps(output, indent=2, default=str)
    if args.out:
        args.out.parent.mkdir(parents=True, exist_ok=True)
        args.out.write_text(text, encoding="utf-8")
    report: Callable[[str], object] = print
    for symbol, data in output["symbols"].items():  # type: ignore[attr-defined]
        states = {
            name: f"{item['quality']}:{item['state']}" for name, item in data["evidence_5m"].items()
        }
        report(f"{symbol} {json.dumps(states)}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
