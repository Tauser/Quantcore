"""Descriptive trend/range and momentum regimes from qualified closed candles.

Thresholds are development defaults chosen before any evaluation; they are not
fitted to outcomes and every evidence records them with its threshold margin.
"""

from collections.abc import Callable, Sequence
from datetime import datetime, timedelta
from decimal import Decimal
from itertools import pairwise
from typing import Annotated, Self

from pydantic import BaseModel, ConfigDict, Field, model_validator

from quantcore.domain.ohlcv import ExactDecimal
from quantcore.intelligence.engine import Finding, Method, classify, nearest_margin
from quantcore.intelligence.evidence import MarketEvidence
from quantcore.intelligence.segment import Segment, visible_segment
from quantcore.quantitative import indicator_momentum, indicator_trend
from quantcore.quantitative.contracts import SeriesId
from quantcore.quantitative.indicator_types import IndicatorBar

TREND = Method(
    "trend",
    "trend-adx-efficiency",
    "1",
    frozenset({"uptrend", "downtrend", "range", "transition"}),
)
MOMENTUM = Method(
    "momentum",
    "momentum-rsi-roc",
    "1",
    frozenset({"positive", "negative", "neutral", "transition"}),
)
_HUNDRED = Decimal(100)


def _sign(value: Decimal) -> int:
    return (value > 0) - (value < 0)


class TrendConfig(BaseModel):
    """ADX strength and Kaufman efficiency ratio thresholds (development defaults)."""

    model_config = ConfigDict(frozen=True, extra="forbid", strict=True)

    adx_period: Annotated[int, Field(gt=1)] = 14
    efficiency_period: Annotated[int, Field(gt=1)] = 20
    adx_trend: ExactDecimal = Decimal(25)
    adx_range: ExactDecimal = Decimal(20)
    efficiency_trend: ExactDecimal = Decimal("0.30")
    efficiency_range: ExactDecimal = Decimal("0.15")

    @model_validator(mode="after")
    def validate_thresholds(self) -> Self:
        if not 0 <= self.adx_range < self.adx_trend <= 100:
            raise ValueError("ADX thresholds must satisfy 0 <= range < trend <= 100")
        if not 0 <= self.efficiency_range < self.efficiency_trend <= 1:
            raise ValueError("efficiency thresholds must satisfy 0 <= range < trend <= 1")
        return self

    @property
    def required(self) -> int:
        return max(2 * self.adx_period, self.efficiency_period + 1)


class MomentumConfig(BaseModel):
    """RSI band around 50 confirmed by the sign of the rate of change."""

    model_config = ConfigDict(frozen=True, extra="forbid", strict=True)

    rsi_period: Annotated[int, Field(gt=1)] = 14
    roc_period: Annotated[int, Field(gt=0)] = 12
    rsi_upper: ExactDecimal = Decimal(55)
    rsi_lower: ExactDecimal = Decimal(45)

    @model_validator(mode="after")
    def validate_band(self) -> Self:
        if not 0 < self.rsi_lower < 50 < self.rsi_upper < 100:
            raise ValueError("RSI band must satisfy 0 < lower < 50 < upper < 100")
        return self

    @property
    def required(self) -> int:
        return max(self.rsi_period, self.roc_period) + 1


def efficiency_ratio(closes: tuple[Decimal, ...], period: int) -> tuple[Decimal, Decimal]:
    """Return (|net change| / path length, net change) over ``period`` transitions."""

    window = closes[-(period + 1) :]
    net = window[-1] - window[0]
    path = sum((abs(right - left) for left, right in pairwise(window)), Decimal(0))
    return (abs(net) / path if path else Decimal(0)), net


def _trend_rule(config: TrendConfig) -> Callable[[Segment], Finding]:
    def rule(segment: Segment) -> Finding:
        adx = indicator_trend.compute("adx", segment.bars, {"period": config.adx_period})
        closes = tuple(bar.close for bar in segment.bars)
        ratio, net = efficiency_ratio(closes, config.efficiency_period)
        strength = adx["adx"]
        di_direction = _sign(adx["plus_di"] - adx["minus_di"])
        trending = strength >= config.adx_trend and ratio >= config.efficiency_trend
        ranging = strength <= config.adx_range and ratio <= config.efficiency_range
        contradictions = []
        if strength >= config.adx_trend and ratio <= config.efficiency_range:
            contradictions.append("adx_trend_vs_efficiency_range")
        if strength <= config.adx_range and ratio >= config.efficiency_trend:
            contradictions.append("adx_range_vs_efficiency_trend")
        if trending and di_direction != _sign(net):
            contradictions.append("directional_index_vs_net_change")
        if trending and not contradictions:
            state = "uptrend" if di_direction > 0 else "downtrend"
        elif ranging:
            state = "range"
        else:
            state = "transition"
        margin = min(
            nearest_margin(strength, (config.adx_range, config.adx_trend), _HUNDRED),
            nearest_margin(ratio, (config.efficiency_range, config.efficiency_trend), Decimal(1)),
        )
        return Finding(
            state=state,
            explanation=(
                f"ADX {strength:.2f} vs {config.adx_range}/{config.adx_trend}; efficiency "
                f"{ratio:.3f} vs {config.efficiency_range}/{config.efficiency_trend}; "
                f"DI direction {di_direction:+d}; net change sign {_sign(net):+d}"
            ),
            measurements={
                "adx": (strength, "%"),
                "plus_di": (adx["plus_di"], "%"),
                "minus_di": (adx["minus_di"], "%"),
                "efficiency_ratio": (ratio, "1"),
                "net_change": (net, segment.series.unit),
            },
            strength=strength,
            margin=margin,
            contradictions=tuple(contradictions),
        )

    return rule


def classify_trend(
    bars: Sequence[IndicatorBar],
    series: SeriesId,
    step: timedelta,
    as_of: datetime,
    config: TrendConfig | None = None,
) -> MarketEvidence:
    config = config or TrendConfig()
    segment = visible_segment(
        bars, series, step, as_of, required=config.required, stale_after=TREND.validity_bars
    )
    return classify(segment, TREND, config, _trend_rule(config))


def _momentum_rule(config: MomentumConfig) -> Callable[[Segment], Finding]:
    def rule(segment: Segment) -> Finding:
        rsi = indicator_momentum.compute("rsi", segment.bars, {"period": config.rsi_period})
        roc = indicator_momentum.compute("roc", segment.bars, {"period": config.roc_period})
        value, change = rsi["value"], roc["value"]
        contradictions: tuple[str, ...] = ()
        if value >= config.rsi_upper and change > 0:
            state = "positive"
        elif value <= config.rsi_lower and change < 0:
            state = "negative"
        elif config.rsi_lower < value < config.rsi_upper:
            state = "neutral"
        else:
            state, contradictions = "transition", ("rsi_vs_rate_of_change",)
        return Finding(
            state=state,
            explanation=(
                f"RSI {value:.2f} vs band {config.rsi_lower}/{config.rsi_upper}; ROC {change:.4f}%"
            ),
            measurements={"rsi": (value, "%"), "rate_of_change": (change, "%")},
            strength=min(_HUNDRED, 2 * abs(value - 50)),
            margin=nearest_margin(value, (config.rsi_lower, config.rsi_upper), _HUNDRED),
            contradictions=contradictions,
        )

    return rule


def classify_momentum(
    bars: Sequence[IndicatorBar],
    series: SeriesId,
    step: timedelta,
    as_of: datetime,
    config: MomentumConfig | None = None,
) -> MarketEvidence:
    config = config or MomentumConfig()
    segment = visible_segment(
        bars, series, step, as_of, required=config.required, stale_after=MOMENTUM.validity_bars
    )
    return classify(segment, MOMENTUM, config, _momentum_rule(config))
