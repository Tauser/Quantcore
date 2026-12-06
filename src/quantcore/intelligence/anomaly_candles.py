"""Candle anomalies of F3.4: spikes, stop-hunt candidates and fair value gaps.

Every rule compares the last bars with a baseline taken from the same visible
segment, published with the baseline size, so that rarity is always relative to a
declared sample. Robust z-scores use the median and the median absolute deviation
(MAD) scaled by 1.4826; a zero MAD has no scale and abstains as ``domain``.

``baseline_exceedance_share`` is the share of baseline bars that would pass the
same threshold against the same baseline: an in-sample false-positive proxy for
the threshold on that series, not an error rate (there is no ground truth).

Stop hunts and fair value gaps operationalize SMC/ICT vocabulary with one explicit
definition each. They describe price structure, never who traded or why, and are
published as ``hypothesis`` with alternative explanations.
"""

from collections.abc import Callable, Sequence
from dataclasses import dataclass
from decimal import Decimal
from typing import Annotated, Self

from pydantic import BaseModel, ConfigDict, Field, model_validator

from quantcore.domain.ohlcv import ExactDecimal
from quantcore.intelligence.engine import Finding, Method, classify, nearest_margin
from quantcore.intelligence.evidence import MarketEvidence
from quantcore.intelligence.regime_levels import Pivot, confirmed_pivots
from quantcore.intelligence.segment import Segment
from quantcore.quantitative.indicator_types import IndicatorBar, MissingInput, WarmUp

SPIKE = Method(
    "anomaly",
    "price-volume-spike",
    "1",
    frozenset(
        {
            "price_spike_up",
            "price_spike_down",
            "volume_spike",
            "price_volume_spike_up",
            "price_volume_spike_down",
            "none",
        }
    ),
)
STOP_HUNT = Method(
    "anomaly",
    "stop-hunt-candidate",
    "1",
    frozenset(
        {
            "stop_hunt_up_candidate",
            "stop_hunt_down_candidate",
            "pool_broken_up",
            "pool_broken_down",
            "no_probe",
            "no_pool",
        }
    ),
)
FAIR_VALUE_GAP = Method(
    "anomaly",
    "smc-fair-value-gap",
    "1",
    frozenset(
        {
            "bullish_fvg_open",
            "bullish_fvg_mitigated",
            "bearish_fvg_open",
            "bearish_fvg_mitigated",
            "none",
        }
    ),
)

MAD_SCALE = Decimal("1.4826")
SPIKE_ALTERNATIVES = (
    "alternative: news or a scheduled event",
    "alternative: thin liquidity at that hour",
    "alternative: data gap or a late correction of the source",
    "alternative: instrument, contract or tick-size change",
)
SMC_NOTE = "SMC/ICT structure is one operational definition; it does not reveal intent"
_FrozenConfig = ConfigDict(frozen=True, extra="forbid", strict=True)
_Positive = Annotated[ExactDecimal, Field(gt=0)]


def median(values: Sequence[Decimal]) -> Decimal:
    ordered = sorted(values)
    middle = len(ordered) // 2
    if len(ordered) % 2:
        return ordered[middle]
    return (ordered[middle - 1] + ordered[middle]) / 2


def robust_scale(values: Sequence[Decimal]) -> tuple[Decimal, Decimal]:
    """Median and scaled MAD; a zero MAD is a domain problem."""

    if not values:
        raise MissingInput("empty baseline")
    center = median(values)
    scale = MAD_SCALE * median([abs(value - center) for value in values])
    if not scale:
        raise ValueError("baseline has no dispersion (zero MAD)")
    return center, scale


def exceedance_share(
    values: Sequence[Decimal], center: Decimal, scale: Decimal, z: Decimal
) -> Decimal:
    return Decimal(sum(1 for value in values if abs(value - center) / scale >= z)) / len(values)


class SpikeConfig(BaseModel):
    """Baseline bars before the last one and robust-z thresholds."""

    model_config = _FrozenConfig

    baseline: Annotated[int, Field(ge=20)] = 60
    price_z: _Positive = Decimal(5)
    volume_z: _Positive = Decimal(5)

    @property
    def required(self) -> int:
        return self.baseline + 2


def _returns(bars: Sequence[IndicatorBar]) -> list[Decimal]:
    return [right.close / left.close - 1 for left, right in zip(bars, bars[1:], strict=False)]


def _spike_rule(config: SpikeConfig) -> Callable[[Segment], Finding]:
    def rule(segment: Segment) -> Finding:
        bars = segment.bars[-config.required :]
        if len(bars) < config.required:
            raise WarmUp(f"{len(bars)} bars, {config.required} required")
        returns = _returns(bars)
        base_returns, last_return = returns[:-1], returns[-1]
        volumes = [bar.base_volume for bar in bars[1:]]
        base_volumes, last_volume = volumes[:-1], volumes[-1]
        r_center, r_scale = robust_scale(base_returns)
        v_center, v_scale = robust_scale(base_volumes)
        return_z = (last_return - r_center) / r_scale
        volume_z = (last_volume - v_center) / v_scale
        last = bars[-1]
        measurements = {
            "return_bps": (10_000 * last_return, "bps"),
            "return_z": (return_z, "robust_z"),
            "volume": (last_volume, segment.series.unit + "_base"),
            "volume_z": (volume_z, "robust_z"),
            "baseline_bars": (Decimal(len(base_returns)), "count"),
            "baseline_exceedance_share": (
                exceedance_share(base_returns, r_center, r_scale, config.price_z),
                "1",
            ),
            "baseline_volume_exceedance_share": (
                Decimal(sum(1 for v in base_volumes if (v - v_center) / v_scale >= config.volume_z))
                / len(base_volumes),
                "1",
            ),
            "hour_utc": (Decimal(last.open_at.hour), "hour"),
        }
        price = abs(return_z) >= config.price_z
        volume = volume_z >= config.volume_z
        side = "up" if return_z > 0 else "down"
        if price and volume:
            state = f"price_volume_spike_{side}"
        elif price:
            state = f"price_spike_{side}"
        elif volume:
            state = "volume_spike"
        else:
            state = "none"
        return Finding(
            state=state,
            explanation=(
                f"last return z {return_z:.2f} and volume z {volume_z:.2f} against "
                f"{len(base_returns)} baseline bars (thresholds {config.price_z}/{config.volume_z})"
            ),
            measurements=measurements,
            strength=min(Decimal(100), 10 * max(abs(return_z), max(volume_z, Decimal(0)))),
            margin=min(
                nearest_margin(abs(return_z), (config.price_z,), config.price_z),
                nearest_margin(volume_z, (config.volume_z,), config.volume_z),
            ),
            contradictions=SPIKE_ALTERNATIVES if state != "none" else (),
        )

    return rule


def classify_spike(segment: Segment, config: SpikeConfig | None = None) -> MarketEvidence:
    config = config or SpikeConfig()
    return classify(segment, SPIKE, config, _spike_rule(config))


class StopHuntConfig(BaseModel):
    """A pool is >= ``min_touches`` confirmed pivots within ``tolerance`` of each other."""

    model_config = _FrozenConfig

    pivot_span: Annotated[int, Field(gt=0)] = 3
    lookback: Annotated[int, Field(gt=10)] = 120
    tolerance: _Positive = Decimal("0.0005")
    min_touches: Annotated[int, Field(ge=2)] = 2
    min_penetration: _Positive = Decimal("0.0002")
    confirm_bars: Annotated[int, Field(gt=0)] = 2

    @model_validator(mode="after")
    def validate_config(self) -> Self:
        if self.tolerance >= 1 or self.min_penetration >= 1:
            raise ValueError("relative tolerances must be below one")
        if self.lookback < 2 * self.pivot_span + self.confirm_bars + 3:
            raise ValueError("lookback cannot hold pivots, a probe and its confirmation")
        return self


@dataclass(frozen=True, slots=True)
class _Pool:
    level: Decimal  # mean of the touches
    touches: int
    extreme: Decimal  # highest touch of a high pool, lowest of a low pool
    last_index: int  # bar index of the latest touch


def _pools(pivots: list[Pivot], config: StopHuntConfig) -> list[_Pool]:
    """Clusters of nearby pivot prices of one kind (all highs or all lows)."""

    high = bool(pivots) and pivots[0].kind == "high"
    groups: list[list[Pivot]] = []
    for pivot in sorted(pivots, key=lambda item: item.price):
        if groups:
            group = groups[-1]
            level = sum((item.price for item in group), Decimal(0)) / len(group)
            if abs(pivot.price / level - 1) <= config.tolerance:
                group.append(pivot)
                continue
        groups.append([pivot])
    return [
        _Pool(
            sum((item.price for item in group), Decimal(0)) / len(group),
            len(group),
            max(item.price for item in group) if high else min(item.price for item in group),
            max(item.index for item in group),
        )
        for group in groups
        if len(group) >= config.min_touches
    ]


def _stop_hunt_rule(config: StopHuntConfig) -> Callable[[Segment], Finding]:
    def rule(segment: Segment) -> Finding:
        bars = segment.bars[-config.lookback :]
        if len(bars) < config.lookback:
            raise WarmUp(f"{len(bars)} bars, {config.lookback} required")
        probe_index = len(bars) - config.confirm_bars - 1
        probe, after = bars[probe_index], bars[probe_index + 1 :]
        pivots = [
            pivot
            for pivot in confirmed_pivots(bars[:probe_index], config.pivot_span)
            if pivot.confirmed_index < probe_index
        ]
        highs = _pools([p for p in pivots if p.kind == "high"], config)
        lows = _pools([p for p in pivots if p.kind == "low"], config)
        measurements: dict[str, tuple[Decimal, str]] = {
            "high_pools": (Decimal(len(highs)), "count"),
            "low_pools": (Decimal(len(lows)), "count"),
            "confirm_bars": (Decimal(config.confirm_bars), "bars"),
        }
        contradictions = (
            SMC_NOTE,
            "alternative: ordinary volatility around a round or obvious level",
            "alternative: thin book, news or a late print",
        )
        if not highs and not lows:
            return Finding(
                state="no_pool",
                explanation=f"no level with {config.min_touches}+ confirmed pivots",
                measurements=measurements,
                contradictions=(SMC_NOTE,),
            )
        # Pools the probe pierces by the minimum penetration; nearest to the extreme.
        above, below = 1 + config.min_penetration, 1 - config.min_penetration

        def untaken(pool: _Pool, high: bool) -> bool:
            # Taken only if a bar after the latest touch already cleared the pool.
            between = bars[pool.last_index + 1 : probe_index]
            if high:
                return all(bar.high < pool.extreme * above for bar in between)
            return all(bar.low > pool.extreme * below for bar in between)

        up = [p.level for p in highs if probe.high >= p.extreme * above and untaken(p, True)]
        down = [p.level for p in lows if probe.low <= p.extreme * below and untaken(p, False)]
        if up and down:
            # Deliberate abstention: an outside bar sweeping both sides is ambiguous.
            raise ValueError("the probe pierced pools on both sides")
        if not up and not down:
            return Finding(
                state="no_probe",
                explanation="the probe bar did not pierce a resting pool",
                measurements=measurements,
                contradictions=(SMC_NOTE,),
            )
        direction = "up" if up else "down"
        level = max(up) if up else min(down)
        extreme = probe.high if up else probe.low
        returned = (
            probe.close < level and all(bar.close < level for bar in after)
            if up
            else probe.close > level and all(bar.close > level for bar in after)
        )
        penetration = abs(extreme / level - 1)
        measurements |= {
            "pool_level": (level, segment.series.unit),
            "penetration_bps": (10_000 * penetration, "bps"),
            "probe_close": (probe.close, segment.series.unit),
            "last_close": (bars[-1].close, segment.series.unit),
        }
        state = f"stop_hunt_{direction}_candidate" if returned else f"pool_broken_{direction}"
        return Finding(
            state=state,
            explanation=(
                f"probe pierced a {direction} pool at {level} by {10_000 * penetration:.1f} bps "
                f"and {'closed back inside for' if returned else 'did not stay inside for'} "
                f"{config.confirm_bars} bars"
            ),
            measurements=measurements,
            strength=min(Decimal(100), 10_000 * penetration),
            margin=nearest_margin(penetration, (config.min_penetration,), config.min_penetration),
            contradictions=contradictions,
        )

    return rule


def classify_stop_hunt(segment: Segment, config: StopHuntConfig | None = None) -> MarketEvidence:
    config = config or StopHuntConfig()
    evidence = classify(segment, STOP_HUNT, config, _stop_hunt_rule(config))
    return evidence.model_copy(update={"nature": "hypothesis"})


class FairValueGapConfig(BaseModel):
    """Three-bar gap: third low above first high (or third high below first low).

    ``min_gap`` is relative to the lower bound of the gap.
    """

    model_config = _FrozenConfig

    lookback: Annotated[int, Field(ge=3)] = 60
    min_gap: _Positive = Decimal("0.0005")


def _gap_rule(config: FairValueGapConfig) -> Callable[[Segment], Finding]:
    def rule(segment: Segment) -> Finding:
        bars = segment.bars[-config.lookback :]
        if len(bars) < config.lookback:
            raise WarmUp(f"{len(bars)} bars, {config.lookback} required")
        gaps: list[tuple[str, int, Decimal, Decimal, str]] = []
        for index in range(2, len(bars)):
            first, third = bars[index - 2], bars[index]
            if third.low > first.high and third.low / first.high - 1 >= config.min_gap:
                kind, low, high = "bullish", first.high, third.low
            elif third.high < first.low and first.low / third.high - 1 >= config.min_gap:
                kind, low, high = "bearish", third.high, first.low
            else:
                continue
            later = bars[index + 1 :]
            if kind == "bullish":
                deepest = min((bar.low for bar in later), default=high)
                status = "filled" if deepest <= low else "mitigated" if deepest < high else "open"
            else:
                deepest = max((bar.high for bar in later), default=low)
                status = "filled" if deepest >= high else "mitigated" if deepest > low else "open"
            gaps.append((kind, index, low, high, status))
        filled = sum(1 for gap in gaps if gap[4] == "filled")
        measurements: dict[str, tuple[Decimal, str]] = {
            "gaps": (Decimal(len(gaps)), "count"),
            "filled_gaps": (Decimal(filled), "count"),
        }
        live = [gap for gap in gaps if gap[4] != "filled"]
        if not live:
            return Finding(
                state="none",
                explanation=f"{len(gaps)} gaps in {len(bars)} bars, none unfilled",
                measurements=measurements,
                contradictions=(SMC_NOTE,),
            )
        kind, index, low, high, status = live[-1]
        measurements |= {
            "gap_low": (low, segment.series.unit),
            "gap_high": (high, segment.series.unit),
            "gap_bps": (10_000 * (high / low - 1), "bps"),
            "age_bars": (Decimal(len(bars) - 1 - index), "bars"),
            "unfilled_gaps": (Decimal(len(live)), "count"),
        }
        return Finding(
            state=f"{kind}_fvg_{status}",
            explanation=(
                f"latest unfilled {kind} gap {low}-{high}, {status}, "
                f"{len(bars) - 1 - index} bars old; {filled} of {len(gaps)} gaps filled"
            ),
            measurements=measurements,
            contradictions=(SMC_NOTE, "alternative: a gap is ordinary fast repricing"),
        )

    return rule


def classify_fair_value_gap(
    segment: Segment, config: FairValueGapConfig | None = None
) -> MarketEvidence:
    config = config or FairValueGapConfig()
    evidence = classify(segment, FAIR_VALUE_GAP, config, _gap_rule(config))
    return evidence.model_copy(update={"nature": "hypothesis"})
