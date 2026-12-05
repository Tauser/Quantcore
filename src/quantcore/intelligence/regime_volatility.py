"""Low/normal/high volatility regime from the causal rank of ATR percent."""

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
from quantcore.quantitative.contracts import SeriesId
from quantcore.quantitative.indicator_averages import smooth
from quantcore.quantitative.indicator_types import IndicatorBar, WarmUp
from quantcore.quantitative.indicator_volatility import true_range

VOLATILITY = Method("volatility", "volatility-atr-rank", "1")


class VolatilityConfig(BaseModel):
    """Rank of the latest ATR% among the preceding ``history`` values only."""

    model_config = ConfigDict(frozen=True, extra="forbid", strict=True)

    atr_period: Annotated[int, Field(gt=0)] = 14
    history: Annotated[int, Field(gt=1)] = 100
    min_history: Annotated[int, Field(gt=1)] = 30
    low_rank: ExactDecimal = Decimal("0.20")
    high_rank: ExactDecimal = Decimal("0.80")

    @model_validator(mode="after")
    def validate_ranks(self) -> Self:
        if self.min_history > self.history:
            raise ValueError("minimum history exceeds the rank history")
        if not 0 < self.low_rank < self.high_rank < 1:
            raise ValueError("rank thresholds must satisfy 0 < low < high < 1")
        return self

    @property
    def required(self) -> int:
        return self.atr_period + 1 + self.min_history


def atr_percent_series(bars: tuple[IndicatorBar, ...], period: int) -> tuple[Decimal, ...]:
    """Wilder ATR% for each bar from index ``period`` onward within one segment."""

    ranges = tuple(true_range(previous, current) for previous, current in pairwise(bars))
    averages = smooth(ranges, period, wilder=True)
    closes = tuple(bar.close for bar in bars[period:])
    return tuple(100 * atr / close for atr, close in zip(averages, closes, strict=True))


def midrank(value: Decimal, history: tuple[Decimal, ...]) -> Decimal:
    """Share of history below ``value``, counting ties as one half."""

    below = sum(1 for item in history if item < value)
    ties = sum(1 for item in history if item == value)
    return (Decimal(below) + Decimal(ties) / 2) / len(history)


def _rule(config: VolatilityConfig) -> Callable[[Segment], Finding]:
    def rule(segment: Segment) -> Finding:
        series = atr_percent_series(segment.bars, config.atr_period)
        history = series[-(config.history + 1) : -1]
        if len(history) < config.min_history:
            raise WarmUp("volatility rank history is incomplete")
        current = series[-1]
        rank = midrank(current, history)
        if rank <= config.low_rank:
            state = "low"
        elif rank >= config.high_rank:
            state = "high"
        else:
            state = "normal"
        return Finding(
            state=state,
            explanation=(
                f"ATR% {current:.4f} ranks {rank:.3f} among {len(history)} prior values; "
                f"thresholds {config.low_rank}/{config.high_rank}"
            ),
            measurements={
                "atr_percent": (current, "%"),
                "rank": (rank, "1"),
                "history_count": (Decimal(len(history)), "count"),
                "history_median": (sorted(history)[len(history) // 2], "%"),
            },
            strength=100 * rank,
            margin=nearest_margin(rank, (config.low_rank, config.high_rank), Decimal(1)),
        )

    return rule


def classify_volatility(
    bars: Sequence[IndicatorBar],
    series: SeriesId,
    step: timedelta,
    as_of: datetime,
    config: VolatilityConfig | None = None,
) -> MarketEvidence:
    config = config or VolatilityConfig()
    segment = visible_segment(
        bars, series, step, as_of, required=config.required, stale_after=VOLATILITY.validity_bars
    )
    return classify(segment, VOLATILITY, config, _rule(config))
