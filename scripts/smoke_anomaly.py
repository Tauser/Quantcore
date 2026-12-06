"""F3.4 smoke: anomaly and cross-venue evidence on real Binance and OKX samples.

Research only, without ground truth of intent. Candles come from the Binance Spot
backfill and the OKX Spot collector (ADR 0009) in two candle stores. The walk-forward
replay assumes each candle became visible ``_DELAY`` after its close, because the
backfill was collected later; the single "as collected" cutoff uses the real receipt
times. Trades and books come from a Binance Spot microstructure collection.

The output measures event rates, abstentions, repetition (deduplication) and the
in-sample baseline exceedance; it says nothing about predictive value.
"""

import argparse
import json
import math
import shutil
import tempfile
from collections import Counter, defaultdict
from collections.abc import Callable
from datetime import datetime, timedelta
from hashlib import sha256
from pathlib import Path
from statistics import median

from audit_microstructure import observations_at

from quantcore.domain.microstructure import Trade
from quantcore.domain.ohlcv import OHLCVCandle
from quantcore.intelligence.anomaly_candles import (
    classify_fair_value_gap,
    classify_spike,
    classify_stop_hunt,
)
from quantcore.intelligence.anomaly_controls import deduplicate, event_rates, session_of
from quantcore.intelligence.anomaly_flow import (
    classify_add_cancel,
    classify_mirror,
    classify_transient,
    tape_window,
)
from quantcore.intelligence.cross_venue import classify_cross_venue, classify_volume_share
from quantcore.intelligence.evidence import MarketEvidence
from quantcore.intelligence.flow_window import book_window, coverage_watermark, flow_window
from quantcore.intelligence.segment import Segment, visible_segment
from quantcore.market_data.book_evidence import replay_book_depth
from quantcore.market_data.micro_sqlite import SQLiteMicroStore
from quantcore.market_data.sqlite import SQLiteCandleStore
from quantcore.quantitative.contracts import SeriesId
from quantcore.quantitative.indicator_types import IndicatorBar
from quantcore.quantitative.orderflow_trades import select_trades

STEP = timedelta(minutes=1)
_DELAY = timedelta(seconds=2)
_HISTORY = 200
_COOLDOWN = timedelta(minutes=15)
_QUIET = frozenset({"none", "aligned", "typical", "no_probe", "no_pool"})
_MICRO_STEP = timedelta(seconds=5)
_MICRO_LAG = timedelta(seconds=8)
_MICRO_SPAN = timedelta(minutes=3)


def _sha(path: Path) -> str:
    return sha256(path.read_bytes()).hexdigest()


def _bars(store: SQLiteCandleStore, venue: str, symbol: str, assumed: bool) -> list[IndicatorBar]:
    bars = []
    for row in store.read_series(venue, "spot", symbol, "1m"):
        if not row.is_final:
            continue
        received = row.provenance.collected_at if isinstance(row, OHLCVCandle) else row.available_at
        bars.append(
            IndicatorBar(
                open_at=row.key.open_time,
                end_at=row.end_time,
                available_at=row.end_time + _DELAY if assumed else max(received, row.end_time),
                open=row.open,
                high=row.high,
                low=row.low,
                close=row.close,
                base_volume=row.volume,
                reference=f"{venue}:{symbol}:1m:{row.key.open_time.isoformat()}",
            )
        )
    return bars


def _series(venue: str, symbol: str) -> SeriesId:
    return SeriesId(
        venue=venue,
        market="spot",
        instrument=symbol,
        source="sqlite-candles",
        dataset="final-ohlcv-1m",
        version="1",
        unit=symbol.split("/")[1],
    )


def _segment(bars: list[IndicatorBar], venue: str, symbol: str, as_of: datetime) -> Segment:
    visible = [bar for bar in bars if bar.end_at <= as_of][-_HISTORY:]
    return visible_segment(visible, _series(venue, symbol), STEP, as_of, required=1, stale_after=2)


def _summary(evidence: MarketEvidence) -> dict[str, object]:
    return {
        "method": f"{evidence.method}/v{evidence.method_version}",
        "quality": evidence.quality,
        "state": evidence.state,
        "nature": evidence.nature,
        "measurements": {item.name: str(item.value) for item in evidence.measurements},
        "fingerprint": evidence.fingerprint(),
    }


def _profile(evaluated: list[MarketEvidence]) -> dict[str, object]:
    states = Counter(
        item.state if item.quality == "valid" else f"abstained:{item.quality}" for item in evaluated
    )
    kept, suppressed = deduplicate(evaluated, cooldown=_COOLDOWN, quiet=_QUIET)
    exceed = [
        float(item.measurement("baseline_exceedance_share"))
        for item in evaluated
        if item.quality == "valid"
        and any(m.name == "baseline_exceedance_share" for m in item.measurements)
    ]
    return {
        "evaluations": len(evaluated),
        "states": dict(sorted(states.items())),
        "events_after_dedup": len(kept),
        "suppressed_repeats": suppressed,
        "events_by_session": event_rates(evaluated, kept, lambda e: session_of(e.as_of)),
        "median_baseline_exceedance_share": median(exceed) if exceed else None,
    }


def _venue_profiles(bars: list[IndicatorBar], venue: str, symbol: str, cutoffs: list[datetime]):
    methods: tuple[tuple[str, Callable[[Segment], MarketEvidence]], ...] = (
        ("spike", classify_spike),
        ("stop_hunt", classify_stop_hunt),
        ("fair_value_gap", classify_fair_value_gap),
    )
    return {
        name: _profile([method(_segment(bars, venue, symbol, t)) for t in cutoffs])
        for name, method in methods
    }


def _candle_symbol(stores: dict[str, SQLiteCandleStore], symbol: str) -> dict[str, object]:
    assumed = {v: _bars(s, v, symbol, True) for v, s in stores.items()}
    real = {v: _bars(s, v, symbol, False) for v, s in stores.items()}
    if not all(assumed.values()):
        raise ValueError(f"missing candles for {symbol}")
    common = sorted({b.end_at for b in assumed["binance"]} & {b.end_at for b in assumed["okx"]})
    cutoffs = [end + _DELAY for end in common]
    result: dict[str, object] = {
        "first_common_open": (common[0] - STEP).isoformat(),
        "last_common_close": common[-1].isoformat(),
        "bars": {v: len(b) for v, b in assumed.items()},
        "common_bars": len(common),
        "missing_in_span": {
            v: int((b[-1].end_at - b[0].open_at) / STEP) - len(b) for v, b in assumed.items()
        },
    }
    for venue in ("binance", "okx"):
        result[venue] = _venue_profiles(assumed[venue], venue, symbol, cutoffs)

    def pairs(fn: Callable[[Segment, Segment], MarketEvidence]) -> list[MarketEvidence]:
        return [
            fn(
                _segment(assumed["binance"], "binance", symbol, t),
                _segment(assumed["okx"], "okx", symbol, t),
            )
            for t in cutoffs
        ]

    divergence = pairs(classify_cross_venue)
    valid = [e for e in divergence if e.quality == "valid"]
    spread = sorted(abs(float(e.measurement("divergence_bps"))) for e in valid)
    cross = _profile(divergence)
    cross["abs_divergence_bps"] = (
        {
            "median": spread[len(spread) // 2],
            "p95": spread[int(0.95 * (len(spread) - 1))],
            "max": spread[-1],
        }
        if spread
        else None
    )
    result["cross_venue"] = cross
    result["volume_share"] = _profile(pairs(classify_volume_share))
    if valid:
        # Independent float check of the last divergence.
        last = valid[-1]
        end = last.as_of - _DELAY
        a = next(b for b in assumed["binance"] if b.end_at == end)
        o = next(b for b in assumed["okx"] if b.end_at == end)
        reference = 10_000 * (float(o.close) / float(a.close) - 1)
        if not math.isclose(reference, float(last.measurement("divergence_bps")), abs_tol=1e-9):
            raise ValueError("divergence differs from the float reference")
        result["float_reference"] = "ok"
    # As collected: real receipt times, one cutoff after the collection.
    final = max(b.available_at for v in real.values() for b in v)
    now = {v: _segment(b, v, symbol, final) for v, b in real.items()}
    first = classify_cross_venue(now["binance"], now["okx"])
    again = classify_cross_venue(now["binance"], now["okx"])
    if first.fingerprint() != again.fingerprint():
        raise ValueError("cross-venue replay differs")
    result["as_collected"] = {
        "cutoff": final.isoformat(),
        "segment_quality": {v: s.quality for v, s in now.items()},
        "cross_venue": _summary(first),
    }
    return result


def candles(binance: Path, okx: Path, symbols: list[str]) -> dict[str, object]:
    with tempfile.TemporaryDirectory() as work:
        stores = {}
        for venue, path in (("binance", binance), ("okx", okx)):
            copy = Path(work) / f"{venue}.sqlite"
            shutil.copyfile(path, copy)
            stores[venue] = SQLiteCandleStore(copy)
        return {symbol: _candle_symbol(stores, symbol) for symbol in symbols}


def micro(path: Path, symbols: list[str]) -> dict[str, object]:
    output: dict[str, object] = {"sha256": _sha(path)}
    with tempfile.TemporaryDirectory() as work:
        copy = Path(work) / "micro.sqlite"
        shutil.copyfile(path, copy)
        store = SQLiteMicroStore(copy)
        for symbol in symbols:
            source = symbol.replace("/", "")
            every = list(observations_at(store, "spot", source, _far_future()))
            if not every:
                output[symbol] = {"unavailable": "no committed observation is readable"}
                continue
            trades = [row for row in every if row.provenance.event_at is not None]
            instrument = every[0].instrument
            trade_rows = [row for row in trades if isinstance(row.data, Trade)]
            events = sorted(row.provenance.event_at for row in trade_rows)  # type: ignore[type-var]
            first = events[0].replace(second=0, microsecond=0) + timedelta(minutes=1)
            last = events[-1] - _MICRO_LAG
            views = list(replay_book_depth(every, instrument=instrument, as_of=_far_future()))
            evaluated: dict[str, list[MarketEvidence]] = defaultdict(list)
            start = first
            while start + _MICRO_SPAN <= last:
                end = start + _MICRO_SPAN
                as_of = end + _MICRO_LAG
                selection = select_trades(
                    trade_rows,
                    instrument=instrument,
                    feed="trade",
                    start=start,
                    end=end,
                    as_of=as_of,
                )
                mark = coverage_watermark(trade_rows, instrument=instrument, as_of=as_of)
                flow = flow_window(selection, step=_MICRO_STEP, watermark=mark)
                evaluated["transient"].append(classify_transient(flow))
                evaluated["mirror"].append(
                    classify_mirror(tape_window(selection, step=_MICRO_STEP, watermark=mark))
                )
                book = book_window(
                    views,
                    start=start,
                    step=_MICRO_STEP,
                    as_of=as_of,
                    max_age=timedelta(seconds=10),
                    required=25,
                )
                evaluated["add_cancel"].append(classify_add_cancel(book, flow))
                start += _MICRO_STEP * 6
            output[symbol] = {
                "trades": len(trade_rows),
                "book_views": len(views),
                "span": [first.isoformat(), last.isoformat()],
                **{name: _profile(items) for name, items in evaluated.items()},
            }
    return output


def _far_future() -> datetime:
    return datetime.fromisoformat("2100-01-01T00:00:00Z")


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--binance", type=Path, required=True)
    parser.add_argument("--okx", type=Path, required=True)
    parser.add_argument("--micro", type=Path)
    parser.add_argument("--symbol", action="append", required=True)
    args = parser.parse_args()
    report: dict[str, object] = {
        "inputs": {
            "binance": _sha(args.binance),
            "okx": _sha(args.okx),
        },
        "candles": candles(args.binance, args.okx, args.symbol),
    }
    if args.micro is not None:
        report["micro"] = micro(args.micro, args.symbol)
    print(json.dumps(report, indent=1, sort_keys=True, default=str))


if __name__ == "__main__":
    main()
