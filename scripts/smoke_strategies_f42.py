"""F4.2 smoke: complementary catalog and composition on frozen real Binance Spot 5m.

Research and simulation only. Spot candles stay blocked for confirmatory use (gate
1.6). The backfill was collected after the fact, so each candle is assumed visible
``_DELAY`` after its close, as in the F3.5-F4.1 smokes. Hourly bars are complete UTC
hours aggregated from the same 5m candles (one observation population). Nothing here
is a predictive claim: the forward table only registers how simulated references
would have been touched, to document false positives, not to validate a strategy.

Checks: every decision validates, replay with later evidence in another order gives
identical decision ids, the composition is reproducible, the universe of the rotation
is comparable or the strategy abstains, and the Market Fusion v1 assessment is
honoured when supplied.
"""

import argparse
import bisect
import json
import statistics
import time
from collections import Counter
from collections.abc import Sequence
from datetime import datetime, timedelta
from decimal import Decimal
from pathlib import Path

from quantcore.intelligence.evidence import MarketEvidence
from quantcore.intelligence.fusion import FusionRequest, UniverseMember, fuse
from quantcore.market_data.sqlite import SQLiteCandleStore
from quantcore.quantitative.contracts import SeriesId
from quantcore.quantitative.indicator_types import IndicatorBar
from quantcore.strategy.catalog import CATALOG, standard_evidence
from quantcore.strategy.complementary import (
    COMPLEMENTARY,
    MarketRotation,
    MarketRotationConfig,
    MultiTimeframeConfig,
    MultiTimeframeConfirmation,
    complementary_evidence,
    series_key,
)
from quantcore.strategy.composition import compose, composition_spec
from quantcore.strategy.conflicts import ConflictPolicy
from quantcore.strategy.contracts import HYPOTHESIS_NOTE, StrategyDecision
from quantcore.strategy.engine import PeerSeries, StrategyContext
from quantcore.strategy.registry import StrategyRegistry

_DELAY = timedelta(seconds=2)
_FIVE = timedelta(minutes=5)
_HOUR = timedelta(hours=1)
_WINDOW = 200
SYMBOLS = {
    "BTC/USDT": "BTC",
    "ETH/USDT": "ETH",
    "SOL/USDT": "SOL",
    "BNB/USDT": "BNB",
    "XRP/USDT": "XRP",
}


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


def _hourly(bars: Sequence[IndicatorBar]) -> list[IndicatorBar]:
    """Complete UTC hours of contiguous 5m bars; partial hours are dropped."""

    buckets: dict[datetime, list[IndicatorBar]] = {}
    for bar in bars:
        buckets.setdefault(bar.open_at.replace(minute=0, second=0, microsecond=0), []).append(bar)
    result = []
    for start, group in sorted(buckets.items()):
        if len(group) != 12 or group[-1].end_at - group[0].open_at != _HOUR:
            continue
        result.append(
            IndicatorBar(
                open_at=start,
                end_at=start + _HOUR,
                available_at=max(bar.available_at for bar in group),
                open=group[0].open,
                high=max(bar.high for bar in group),
                low=min(bar.low for bar in group),
                close=group[-1].close,
                base_volume=sum((bar.base_volume for bar in group), Decimal(0)),
                reference=f"{group[0].reference}+1h",
            )
        )
    return result


def _series(symbol: str, dataset: str = "final-ohlcv-5m") -> SeriesId:
    return SeriesId(
        venue="binance",
        market="spot",
        instrument=symbol,
        source="sqlite-candles",
        dataset=dataset,
        version="1",
        unit=symbol.split("/")[1],
    )


class _Symbol:
    def __init__(self, path: Path, symbol: str) -> None:
        self.symbol = symbol
        self.bars = _bars(path, symbol)
        self.ends = [bar.end_at for bar in self.bars]
        self.hours = _hourly(self.bars)
        self.hour_ends = [bar.end_at for bar in self.hours]
        self.series = _series(symbol)
        self.hour_series = _series(symbol, "final-ohlcv-5m-agg-1h")
        self.index = {bar.end_at: position + 1 for position, bar in enumerate(self.bars)}

    def visible(self, as_of: datetime) -> tuple[IndicatorBar, ...]:
        end = bisect.bisect_right(self.ends, as_of)
        return tuple(self.bars[max(0, end - _WINDOW) : end])

    def visible_hours(self, as_of: datetime) -> tuple[IndicatorBar, ...]:
        end = bisect.bisect_right(self.hour_ends, as_of)
        return tuple(self.hours[max(0, end - _WINDOW) : end])

    def evidence(self, as_of: datetime) -> tuple[MarketEvidence, ...]:
        visible = self.visible(as_of)
        higher = (self.visible_hours(as_of), self.hour_series, _HOUR)
        return standard_evidence(visible, self.series, _FIVE, as_of) + complementary_evidence(
            visible, self.series, _FIVE, as_of, higher=higher
        )


def _forward(decision: StrategyDecision, symbol: _Symbol) -> str:
    """Which simulated reference a later bar touched first within the signal horizon."""

    references = decision.references
    assert references is not None and decision.bars is not None
    start = symbol.index.get(decision.bars.window_end)
    if start is None:
        return "no_data"
    horizon = decision.horizon // _FIVE
    later = symbol.bars[start : start + horizon]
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


def _registry() -> StrategyRegistry:
    strategies = [cls() for cls in CATALOG]
    universe = tuple(sorted(series_key(_series(symbol)) for symbol in SYMBOLS))
    for cls in COMPLEMENTARY:
        if cls is MultiTimeframeConfirmation:
            strategies.append(MultiTimeframeConfirmation(MultiTimeframeConfig(higher_minutes=60)))
        elif cls is MarketRotation:
            strategies.append(MarketRotation(MarketRotationConfig(universe=universe)))
        else:
            strategies.append(cls())
    return StrategyRegistry(strategies)


def run(path: Path, every: timedelta, fusion: bool) -> dict[str, object]:
    registry = _registry()
    symbols = [_Symbol(path, symbol) for symbol in SYMBOLS]
    status: Counter[str] = Counter()
    reasons: Counter[str] = Counter()
    fused_status: Counter[str] = Counter()
    forward: Counter[str] = Counter()
    resolutions: Counter[str] = Counter()
    priority: Counter[str] = Counter()
    support: Counter[str] = Counter()
    shared: Counter[str] = Counter()
    pairs: Counter[str] = Counter()
    checks: Counter[str] = Counter()
    timings: list[float] = []
    first = max(s.bars[0].open_at for s in symbols) + _FIVE * (_WINDOW + 10)
    moment = first.replace(minute=0, second=0, microsecond=0) + _DELAY
    last = min(s.bars[-1].available_at for s in symbols)
    # Frozen before the first cutoff; nothing below changes the registry or policy.
    spec = composition_spec(registry, moment)
    priority_spec = composition_spec(registry, moment, ConflictPolicy(mode="priority"))
    cutoffs = 0
    while moment <= last:
        windows = {s.symbol: s.visible(moment) for s in symbols}
        for symbol in symbols:
            visible = windows[symbol.symbol]
            evidence = symbol.evidence(moment)
            peers = tuple(
                PeerSeries(other.series, windows[other.symbol])
                for other in symbols
                if other is not symbol
            )
            context = StrategyContext(symbol.series, _FIVE, moment, visible, evidence, peers=peers)
            started = time.perf_counter()
            decisions = registry.evaluate(context)
            timings.append(time.perf_counter() - started)
            cutoffs += 1
            later_moment = moment + _FIVE
            later = symbol.evidence(later_moment)
            replay = registry.evaluate(
                StrategyContext(
                    symbol.series, _FIVE, moment, visible, (*later, *evidence[::-1]), peers=peers
                )
            )
            checks["replay_equal"] += [d.decision_id for d in decisions] == [
                d.decision_id for d in replay
            ]
            for decision in decisions:
                name = decision.strategy
                status[f"{name}:{decision.status}"] += 1
                for code in decision.reason_codes:
                    reasons[f"{name}:{code.partition(':')[0]}"] += 1
                if decision.status == "signal":
                    forward[f"{name}:{_forward(decision, symbol)}"] += 1
            composed = compose(spec, registry, decisions)
            checks["composition_replay"] += compose(spec, registry, decisions[::-1]) == composed
            resolutions[composed.resolution.reason] += 1
            chosen = compose(priority_spec, registry, decisions)
            priority[chosen.resolution.reason] += 1
            if composed.resolution.status == "selected":
                support[f"supporting:{len(composed.supporting)}"] += 1
                support[f"populations:{composed.independent_support}"] += 1
                shared["with_shared_evidence"] += bool(composed.shared_evidence)
                shared["with_hypothesis_note"] += HYPOTHESIS_NOTE in composed.notes
            signals = sorted(d.strategy for d in decisions if d.status == "signal")
            for left_index, left in enumerate(signals):
                for right in signals[left_index + 1 :]:
                    pairs[f"{left}+{right}"] += 1
            if fusion:
                asset = SYMBOLS[symbol.symbol]
                universe = (UniverseMember(asset=asset, instruments=(symbol.symbol,)),)
                request = FusionRequest(
                    as_of=moment, market="spot", horizon=_FIVE, universe=universe
                )
                assessment = fuse(request, evidence).assessment(asset)
                fused = registry.evaluate(
                    StrategyContext(
                        symbol.series,
                        _FIVE,
                        moment,
                        visible,
                        evidence,
                        assessment,
                        asset,
                        peers,
                    )
                )
                for item in fused:
                    fused_status[f"{item.strategy}:{item.status}"] += 1
        moment += every
    ordered = sorted(timings)
    return {
        "source": str(path),
        "registry_fingerprint": registry.fingerprint(),
        "composition_fingerprint": spec.fingerprint(),
        "strategies": [f"{d.name}@{d.version} ({d.maturity})" for d in registry.definitions()],
        "cadence": str(every),
        "symbols": {
            s.symbol: {
                "bars": len(s.bars),
                "hours": len(s.hours),
                "first_bar": s.bars[0].open_at.isoformat(),
                "last_bar": s.bars[-1].end_at.isoformat(),
            }
            for s in symbols
        },
        "cutoffs": cutoffs,
        "status": dict(sorted(status.items())),
        "reasons": dict(sorted(reasons.items())),
        "status_with_fusion": dict(sorted(fused_status.items())),
        "forward_reference_touch": dict(sorted(forward.items())),
        "composition_abstain_policy": dict(sorted(resolutions.items())),
        "composition_priority_policy": dict(sorted(priority.items())),
        "composition_support": dict(sorted(support.items())),
        "composition_shared": dict(shared),
        "simultaneous_signal_pairs": dict(pairs.most_common(15)),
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
            "hourly bars are aggregates of the same 5m population",
            "forward table registers reference touches, not strategy validation",
        ],
    }


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--candles", type=Path, required=True)
    parser.add_argument("--every-minutes", type=int, default=60)
    parser.add_argument("--no-fusion", action="store_true")
    parser.add_argument("--out", type=Path)
    args = parser.parse_args()
    report = run(args.candles, timedelta(minutes=args.every_minutes), not args.no_fusion)
    text = json.dumps(report, indent=2, ensure_ascii=False)
    if args.out:
        args.out.write_text(text + "\n", encoding="utf-8")
    print(text)


if __name__ == "__main__":
    main()
