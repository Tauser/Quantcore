"""F4.1 smoke: the v1 strategy catalog on frozen real Binance Spot 5m candles.

Research and simulation only. Spot candles stay blocked for confirmatory use (gate
1.6). The F3.5 backfill was collected after the fact, so each candle is assumed
visible ``_DELAY`` after its close, as in the F3.5 and F3.6 smokes. Nothing here is
a predictive claim: the forward table only registers how simulated references would
have been touched, to document false positives, not to validate any strategy.

Checks: every decision validates, replay gives identical decision ids, evidence
published after the cutoff does not change a decision, the signal cycle is
idempotent, conflicts are resolved by the declared policy, and the Market Fusion v1
assessment is honoured when supplied.
"""

import argparse
import json
import statistics
import time
from collections import Counter
from collections.abc import Sequence
from datetime import datetime, timedelta
from pathlib import Path

from quantcore.intelligence.evidence import MarketEvidence
from quantcore.intelligence.fusion import FusionRequest, UniverseMember, fuse
from quantcore.market_data.sqlite import SQLiteCandleStore
from quantcore.quantitative.contracts import SeriesId
from quantcore.quantitative.indicator_types import IndicatorBar
from quantcore.strategy.catalog import standard_evidence
from quantcore.strategy.conflicts import ConflictPolicy, resolve
from quantcore.strategy.contracts import StrategyDecision
from quantcore.strategy.cycle import SignalCycle
from quantcore.strategy.engine import StrategyContext
from quantcore.strategy.registry import default_registry

_DELAY = timedelta(seconds=2)
_FIVE = timedelta(minutes=5)
_WINDOW = 200
SYMBOLS = {"BTC/USDT": "BTC", "ETH/USDT": "ETH"}


def _bars(path: Path, symbol: str) -> list[IndicatorBar]:
    store = SQLiteCandleStore(path)
    result = [
        IndicatorBar(
            open_at=row.key.open_time,
            end_at=row.end_time,
            available_at=row.end_time + _DELAY,
            open=row.open,
            high=row.high,
            low=row.low,
            close=row.close,
            base_volume=row.volume,
            reference=f"binance:{symbol}:5m:{row.key.open_time.isoformat()}",
        )
        for row in store.read_series("binance", "spot", symbol, "5m")
        if row.is_final
    ]
    del store
    if not result:
        raise ValueError(f"no final 5m candles for {symbol}")
    return result


def _series(symbol: str) -> SeriesId:
    return SeriesId(
        venue="binance",
        market="spot",
        instrument=symbol,
        source="sqlite-candles",
        dataset="final-ohlcv-5m",
        version="1",
        unit=symbol.split("/")[1],
    )


def _visible(bars: Sequence[IndicatorBar], as_of: datetime) -> tuple[IndicatorBar, ...]:
    return tuple(bar for bar in bars if bar.end_at <= as_of)[-_WINDOW:]


def _forward(
    decision: StrategyDecision, bars: Sequence[IndicatorBar], index: dict[datetime, int]
) -> str:
    """Which simulated reference a later bar touched first within the signal horizon."""

    references = decision.references
    assert references is not None and decision.bars is not None
    start = index.get(decision.bars.window_end)
    if start is None:
        return "no_data"
    horizon = decision.horizon // _FIVE
    later = bars[start : start + horizon]
    if len(later) < horizon:
        return "no_data"
    long = decision.direction == "long"
    for bar in later:
        stop = bar.low <= references.stop if long else bar.high >= references.stop
        target = bar.high >= references.target if long else bar.low <= references.target
        if stop and target:
            return "both_same_bar"
        if stop:
            return "stop_first"
        if target:
            return "target_first"
    return "neither"


def run(path: Path, every: timedelta) -> dict[str, object]:
    registry = default_registry()
    report: dict[str, object] = {
        "source": str(path),
        "registry_fingerprint": registry.fingerprint(),
        "strategies": [f"{d.name}@{d.version}" for d in registry.definitions()],
        "cadence": str(every),
    }
    status: Counter[str] = Counter()
    reasons: Counter[str] = Counter()
    fused_status: Counter[str] = Counter()
    forward: Counter[str] = Counter()
    resolutions: Counter[str] = Counter()
    priority: Counter[str] = Counter()
    cycle_events: Counter[str] = Counter()
    timings: list[float] = []
    checks = Counter[str]()
    per_symbol: dict[str, object] = {}
    for symbol, asset in SYMBOLS.items():
        bars = _bars(path, symbol)
        series = _series(symbol)
        index = {bar.end_at: position + 1 for position, bar in enumerate(bars)}
        first = bars[0].open_at + _FIVE * (_WINDOW + 10)
        moment = first.replace(minute=0, second=0, microsecond=0) + _DELAY
        cycle = SignalCycle()
        cursor = 0
        cutoffs = 0
        universe = (UniverseMember(asset=asset, instruments=(symbol,)),)
        while moment <= bars[-1].available_at:
            visible = _visible(bars, moment)
            evidence: tuple[MarketEvidence, ...] = standard_evidence(visible, series, _FIVE, moment)
            context = StrategyContext(series, _FIVE, moment, visible, evidence)
            started = time.perf_counter()
            decisions = registry.evaluate(context)
            timings.append(time.perf_counter() - started)
            cutoffs += 1
            # Replay and later evidence must not change the decisions.
            later_moment = moment + _FIVE
            later = standard_evidence(_visible(bars, later_moment), series, _FIVE, later_moment)
            replay = registry.evaluate(
                StrategyContext(series, _FIVE, moment, visible, (*later, *evidence[::-1]))
            )
            checks["replay_equal"] += [d.decision_id for d in decisions] == [
                d.decision_id for d in replay
            ]
            request = FusionRequest(as_of=moment, market="spot", horizon=_FIVE, universe=universe)
            assessment = fuse(request, evidence).assessment(asset)
            with_fusion = registry.evaluate(
                StrategyContext(series, _FIVE, moment, visible, evidence, assessment, asset)
            )
            for decision, fused in zip(decisions, with_fusion, strict=True):
                name = decision.strategy
                status[f"{name}:{decision.status}"] += 1
                fused_status[f"{name}:{fused.status}"] += 1
                for code in decision.reason_codes:
                    reasons[f"{name}:{code.partition(':')[0]}"] += 1
                if decision.status == "signal":
                    forward[f"{name}:{_forward(decision, bars, index)}"] += 1
            resolutions[resolve(registry, decisions).reason] += 1
            priority[resolve(registry, decisions, ConflictPolicy(mode="priority")).reason] += 1
            # Feed the cycle bars that closed since the previous cutoff, then decisions.
            while cursor < len(bars) and bars[cursor].available_at <= moment:
                cycle, events = cycle.observe(series, bars[cursor])
                cycle_events.update(e.kind for e in events)
                cursor += 1
            for decision in decisions:
                cycle, events = cycle.apply(decision)
                cycle_events.update(e.kind for e in events)
                again, repeat = cycle.apply(decision)
                checks["cycle_idempotent"] += again is cycle and repeat[0].kind == "duplicate"
            moment += every
        per_symbol[symbol] = {
            "bars": len(bars),
            "first_bar": bars[0].open_at.isoformat(),
            "last_bar": bars[-1].end_at.isoformat(),
            "cutoffs": cutoffs,
        }
    ordered = sorted(timings)
    report |= {
        "symbols": per_symbol,
        "status": dict(sorted(status.items())),
        "reasons": dict(sorted(reasons.items())),
        "status_with_fusion": dict(sorted(fused_status.items())),
        "forward_reference_touch": dict(sorted(forward.items())),
        "resolution_abstain_policy": dict(sorted(resolutions.items())),
        "resolution_priority_policy": dict(sorted(priority.items())),
        "cycle_events": dict(sorted(cycle_events.items())),
        "checks": dict(checks),
        "evaluation_seconds_per_cutoff": {
            "count": len(ordered),
            "p50": statistics.median(ordered),
            "p95": ordered[int(0.95 * (len(ordered) - 1))],
            "p99": ordered[int(0.99 * (len(ordered) - 1))],
        },
        "notes": [
            "research and simulation only; Spot candles blocked for confirmatory use",
            "visibility assumed 2 s after close (after-the-fact backfill)",
            "forward table registers reference touches, not strategy validation",
        ],
    }
    return report


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--candles", type=Path, required=True)
    parser.add_argument("--every-minutes", type=int, default=60)
    parser.add_argument("--out", type=Path)
    args = parser.parse_args()
    report = run(args.candles, timedelta(minutes=args.every_minutes))
    text = json.dumps(report, indent=2, ensure_ascii=False)
    if args.out:
        args.out.write_text(text + "\n", encoding="utf-8")
    print(text)


if __name__ == "__main__":
    main()
