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

VOLATILITY = Method(
    "volatility", "volatility-atr-rank", "2", frozenset({"low", "normal", "high", "transition"})
)


class VolatilityConfig(BaseModel):
    """Rank of the latest ATR% among the preceding ``history`` values only.

    ``transition_lag`` compares the current band with the band ``lag`` bars earlier,
    each ranked against its own preceding history; a band change is ``transition``.
    """

    model_config = ConfigDict(frozen=True, extra="forbid", strict=True)

    atr_period: Annotated[int, Field(gt=0)] = 14
    history: Annotated[int, Field(gt=1)] = 100
    min_history: Annotated[int, Field(gt=1)] = 30
    low_rank: ExactDecimal = Decimal("0.20")
    high_rank: ExactDecimal = Decimal("0.80")
    transition_lag: Annotated[int, Field(gt=0)] = 5

    @model_validator(mode="after")
    def validate_ranks(self) -> Self:
        if self.min_history > self.history:
            raise ValueError("minimum history exceeds the rank history")
        if not 0 < self.low_rank < self.high_rank < 1:
            raise ValueError("rank thresholds must satisfy 0 < low < high < 1")
        return self

    @property
    def required(self) -> int:
        return self.atr_period + 1 + self.min_history + self.transition_lag

    def band(self, rank: Decimal) -> str:
        if rank <= self.low_rank:
            return "low"
        if rank >= self.high_rank:
            return "high"
        return "normal"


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


def _ranked(
    series: tuple[Decimal, ...], end: int, config: VolatilityConfig
) -> tuple[Decimal, tuple[Decimal, ...]]:
    """Rank of ``series[end - 1]`` among at most ``history`` values strictly before it."""

    history = series[max(0, end - 1 - config.history) : end - 1]
    if len(history) < config.min_history:
        raise WarmUp("volatility rank history is incomplete")
    return midrank(series[end - 1], history), history


def _rule(config: VolatilityConfig) -> Callable[[Segment], Finding]:
    def rule(segment: Segment) -> Finding:
        series = atr_percent_series(segment.bars, config.atr_period)
        current = series[-1]
        rank, history = _ranked(series, len(series), config)
        previous_rank, _ = _ranked(series, len(series) - config.transition_lag, config)
        band, previous_band = config.band(rank), config.band(previous_rank)
        state = band if band == previous_band else "transition"
        return Finding(
            state=state,
            explanation=(
                f"ATR% {current:.4f} ranks {rank:.3f} among {len(history)} prior values; "
                f"thresholds {config.low_rank}/{config.high_rank}; band {previous_band} "
                f"{config.transition_lag} bars earlier (rank {previous_rank:.3f}), now {band}"
            ),
            measurements={
                "atr_percent": (current, "%"),
                "rank": (rank, "1"),
                "previous_rank": (previous_rank, "1"),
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
