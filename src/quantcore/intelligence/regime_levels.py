"""Support/resistance from confirmed pivots, breakout/retest and RSI divergences.

A pivot at bar ``i`` needs ``span`` later bars, so it is known only once bar
``i + span`` is available. Levels, breakouts and divergences use confirmed pivots only.
"""

from collections.abc import Callable, Sequence
from dataclasses import dataclass
from datetime import datetime, timedelta
from decimal import Decimal
from typing import Annotated, Literal, Self

from pydantic import BaseModel, ConfigDict, Field, model_validator

from quantcore.domain.ohlcv import ExactDecimal
from quantcore.intelligence.engine import Finding, Method, classify
from quantcore.intelligence.evidence import MarketEvidence
from quantcore.intelligence.segment import Segment, visible_segment
from quantcore.quantitative.contracts import SeriesId
from quantcore.quantitative.indicator_momentum import rsi_series
from quantcore.quantitative.indicator_types import IndicatorBar, MissingInput

LEVELS = Method(
    "levels",
    "levels-confirmed-pivots",
    "1",
    frozenset(
        {"no_levels", "between_levels", "above_resistances", "below_supports", "partial_levels"}
    ),
)
BREAKOUT = Method(
    "breakout",
    "breakout-retest-pivots",
    "1",
    frozenset(
        {"no_breakout"}
        | {f"{phase}_{side}" for phase in ("breakout", "retest") for side in ("up", "down")}
        | {f"failed_breakout_{side}" for side in ("up", "down")}
    ),
)
DIVERGENCE = Method(
    "divergence",
    "divergence-rsi-pivots",
    "1",
    frozenset({"none", "bearish", "bullish", "conflicting"}),
)
type Phase = Literal["none", "breakout", "retest", "failed"]


@dataclass(frozen=True, slots=True)
class Pivot:
    kind: Literal["high", "low"]
    index: int
    price: Decimal
    confirmed_index: int
    confirmed_at: datetime


class LevelsConfig(BaseModel):
    """Pivot span, recent-level count, lookback and relative tolerance."""

    model_config = ConfigDict(frozen=True, extra="forbid", strict=True)

    pivot_span: Annotated[int, Field(gt=0)] = 3
    max_levels: Annotated[int, Field(gt=0)] = 5
    lookback: Annotated[int, Field(gt=2)] = 200
    tolerance: ExactDecimal = Decimal("0.001")
    rsi_period: Annotated[int, Field(gt=1)] = 14

    @model_validator(mode="after")
    def validate_config(self) -> Self:
        if not 0 <= self.tolerance < 1:
            raise ValueError("tolerance must be in [0, 1)")
        if self.lookback < 2 * self.pivot_span + 1:
            raise ValueError("lookback cannot hold one pivot and its confirmation")
        return self

    @property
    def required(self) -> int:
        return 2 * self.pivot_span + 1


def confirmed_pivots(bars: tuple[IndicatorBar, ...], span: int) -> tuple[Pivot, ...]:
    """Strict on the left, non-strict on the right, so equal highs keep the first one."""

    pivots = []
    for index in range(span, len(bars) - span):
        left, right = bars[index - span : index], bars[index + 1 : index + span + 1]
        bar = bars[index]
        confirmed = index + span
        known = max(item.available_at for item in bars[index : confirmed + 1])
        if bar.high > max(item.high for item in left) and bar.high >= max(
            item.high for item in right
        ):
            pivots.append(Pivot("high", index, bar.high, confirmed, known))
        if bar.low < min(item.low for item in left) and bar.low <= min(item.low for item in right):
            pivots.append(Pivot("low", index, bar.low, confirmed, known))
    return tuple(pivots)


def _recent(
    config: LevelsConfig, segment: Segment
) -> tuple[tuple[IndicatorBar, ...], tuple[Pivot, ...]]:
    bars = segment.bars[-config.lookback :]
    return bars, confirmed_pivots(bars, config.pivot_span)


def _levels_rule(config: LevelsConfig) -> Callable[[Segment], Finding]:
    def rule(segment: Segment) -> Finding:
        bars, pivots = _recent(config, segment)
        close = bars[-1].close
        highs = [pivot.price for pivot in pivots if pivot.kind == "high"][-config.max_levels :]
        lows = [pivot.price for pivot in pivots if pivot.kind == "low"][-config.max_levels :]
        above = [price for price in highs if price > close]
        below = [price for price in lows if price < close]
        measurements = {
            "close": (close, segment.series.unit),
            "confirmed_highs": (Decimal(len(highs)), "count"),
            "confirmed_lows": (Decimal(len(lows)), "count"),
            "confirmation_delay": (Decimal(config.pivot_span), "bars"),
        }
        if above:
            measurements["nearest_resistance"] = (min(above), segment.series.unit)
            measurements["resistance_distance"] = (100 * (min(above) / close - 1), "%")
        if below:
            measurements["nearest_support"] = (max(below), segment.series.unit)
            measurements["support_distance"] = (100 * (1 - max(below) / close), "%")
        if not highs and not lows:
            state = "no_levels"
        elif above and below:
            state = "between_levels"
        elif highs and not above:
            state = "above_resistances"
        elif lows and not below:
            state = "below_supports"
        else:
            state = "partial_levels"
        return Finding(
            state=state,
            explanation=(
                f"{len(highs)} confirmed highs and {len(lows)} lows in {len(bars)} bars "
                f"(span {config.pivot_span}); close {close}"
            ),
            measurements=measurements,
        )

    return rule


def _phase(
    bars: tuple[IndicatorBar, ...], pivot: Pivot, tolerance: Decimal, up: bool
) -> tuple[Phase, int]:
    level = pivot.price
    outer = level * (1 + tolerance) if up else level * (1 - tolerance)
    inner = level * (1 - tolerance) if up else level * (1 + tolerance)
    phase: Phase = "none"
    event = -1
    for index in range(pivot.confirmed_index + 1, len(bars)):
        bar = bars[index]
        beyond = bar.close > outer if up else bar.close < outer
        back = bar.close < inner if up else bar.close > inner
        touched = bar.low <= outer if up else bar.high >= outer
        if phase in ("none", "failed") and beyond:
            phase, event = "breakout", index
        elif phase in ("breakout", "retest") and back:
            phase, event = "failed", index
        elif phase == "breakout" and touched:
            phase, event = "retest", index
    return phase, event


def _breakout_rule(config: LevelsConfig) -> Callable[[Segment], Finding]:
    def rule(segment: Segment) -> Finding:
        bars, pivots = _recent(config, segment)
        outcomes = []
        measurements: dict[str, tuple[Decimal, str]] = {}
        for kind, up, name in (("high", True, "up"), ("low", False, "down")):
            candidates = [pivot for pivot in pivots if pivot.kind == kind]
            if not candidates:
                continue
            pivot = candidates[-1]
            phase, event = _phase(bars, pivot, config.tolerance, up)
            measurements[f"{name}_level"] = (pivot.price, segment.series.unit)
            if phase != "none":
                outcomes.append((event, phase, name))
                measurements[f"{name}_event_age"] = (Decimal(len(bars) - 1 - event), "bars")
        if not measurements:
            raise MissingInput("no confirmed pivot to test for a breakout")
        contradictions: tuple[str, ...] = ()
        if not outcomes:
            state = "no_breakout"
        else:
            event, phase, name = max(outcomes)
            state = f"failed_breakout_{name}" if phase == "failed" else f"{phase}_{name}"
            active = [item for item in outcomes if item[1] != "failed"]
            if len(active) == 2:
                contradictions = ("breakout_up_and_down_active",)
        return Finding(
            state=state,
            explanation=(
                f"latest confirmed levels tested with tolerance {config.tolerance}; "
                f"outcomes {sorted((name, phase) for _, phase, name in outcomes)}"
            ),
            measurements=measurements,
            contradictions=contradictions,
        )

    return rule


def _divergence_rule(config: LevelsConfig) -> Callable[[Segment], Finding]:
    def rule(segment: Segment) -> Finding:
        bars, pivots = _recent(config, segment)
        values = rsi_series(tuple(bar.close for bar in bars), config.rsi_period)

        def rsi(index: int) -> Decimal | None:
            return values[index - config.rsi_period] if index >= config.rsi_period else None

        found = []
        measurements: dict[str, tuple[Decimal, str]] = {}
        for kind, label in (("high", "bearish"), ("low", "bullish")):
            usable = [
                (pivot, value)
                for pivot in pivots
                if pivot.kind == kind and (value := rsi(pivot.index)) is not None
            ]
            if len(usable) < 2:
                continue
            (first, first_rsi), (last, last_rsi) = usable[-2], usable[-1]
            measurements[f"{kind}_price_change"] = (last.price - first.price, segment.series.unit)
            measurements[f"{kind}_rsi_change"] = (last_rsi - first_rsi, "%")
            price_up = last.price > first.price
            rsi_up = last_rsi > first_rsi
            if (kind == "high" and price_up and not rsi_up and last_rsi != first_rsi) or (
                kind == "low" and not price_up and last.price != first.price and rsi_up
            ):
                found.append(label)
        if not measurements:
            raise MissingInput("two confirmed pivots with defined RSI are required")
        contradictions: tuple[str, ...] = ()
        if len(found) == 2:
            state, contradictions = "conflicting", ("bearish_and_bullish_divergence",)
        elif found:
            state = found[0]
        else:
            state = "none"
        return Finding(
            state=state,
            explanation=f"last two confirmed pivots per side versus RSI({config.rsi_period})",
            measurements=measurements,
            contradictions=contradictions,
        )

    return rule


def _run(
    method: Method,
    rule: Callable[[LevelsConfig], Callable[[Segment], Finding]],
    bars: Sequence[IndicatorBar],
    series: SeriesId,
    step: timedelta,
    as_of: datetime,
    config: LevelsConfig | None,
) -> MarketEvidence:
    config = config or LevelsConfig()
    segment = visible_segment(
        bars, series, step, as_of, required=config.required, stale_after=method.validity_bars
    )
    return classify(segment, method, config, rule(config))


def classify_levels(
    bars: Sequence[IndicatorBar],
    series: SeriesId,
    step: timedelta,
    as_of: datetime,
    config: LevelsConfig | None = None,
) -> MarketEvidence:
    return _run(LEVELS, _levels_rule, bars, series, step, as_of, config)


def classify_breakout(
    bars: Sequence[IndicatorBar],
    series: SeriesId,
    step: timedelta,
    as_of: datetime,
    config: LevelsConfig | None = None,
) -> MarketEvidence:
    return _run(BREAKOUT, _breakout_rule, bars, series, step, as_of, config)


def classify_divergence(
    bars: Sequence[IndicatorBar],
    series: SeriesId,
    step: timedelta,
    as_of: datetime,
    config: LevelsConfig | None = None,
) -> MarketEvidence:
    return _run(DIVERGENCE, _divergence_rule, bars, series, step, as_of, config)
