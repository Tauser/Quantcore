"""Contracts of the Performance Engine (F5.3): spec, inputs and metric results.

Everything here describes *simulated* results of a research run. A metric is either a
value or an explicit reason it is undefined; it is never a silent zero. Financial values
are exact Decimals serialized as text (floats and booleans are rejected by the types).
"""

import hashlib
from datetime import timedelta
from decimal import Decimal
from typing import Annotated, Literal, Self

from pydantic import BaseModel, ConfigDict, Field, model_validator

from quantcore.domain.ohlcv import ExactDecimal, UTCTimestamp
from quantcore.risk.contracts import Fraction, Nonnegative, Positive, Rate, Text

SPEC_VERSION = "1"
_Frozen = ConfigDict(frozen=True, extra="forbid", strict=True)
SECONDS_PER_YEAR = Decimal(365 * 24 * 3600)

type Reliability = Literal["ok", "small_sample"]


class PerformanceSpec(BaseModel):
    """Domain, denominators, window, frequency and annualization, declared up front.

    * Return: ``equity[t] / equity[t-1] - 1`` per ``period``; the denominator is the
      equity at the start of the period, net of every cost already charged by the ledger.
    * Annualization: ``periods_per_year = 365 d / period`` (crypto trades every day) and
      only when the window has at least ``min_annualization_window``; shorter windows keep
      the per-period and total figures and mark the annualized ones undefined.
    * Risk-free: ``risk_free_annual`` divided linearly by ``periods_per_year`` (simple
      convention), also the minimum acceptable return of Sortino.
    * Confidence: stationary bootstrap of the returns (mean block ``block_length``
      periods, ``None`` meaning ``round(n ** (1/3))``) and an i.i.d. bootstrap of trades,
      ``resamples`` draws, percentile interval, seed ``seed``.
    """

    model_config = _Frozen

    version: Literal["1"] = "1"
    period: Annotated[timedelta, Field(gt=timedelta(0))] = timedelta(hours=1)
    risk_free_annual: Rate = Decimal(0)
    min_annualization_window: Annotated[timedelta, Field(gt=timedelta(0))] = timedelta(days=30)
    min_returns: Annotated[int, Field(ge=2)] = 30
    min_trades: Annotated[int, Field(ge=2)] = 30
    confidence: Fraction = Decimal("0.95")
    resamples: Annotated[int, Field(ge=50, le=20000)] = 1000
    block_length: Annotated[int, Field(ge=1)] | None = None
    seed: Annotated[int, Field(ge=0)] = 0

    @model_validator(mode="after")
    def validate_spec(self) -> Self:
        if not Decimal("0.5") <= self.confidence < 1:
            raise ValueError("confidence must lie in [0.5, 1)")
        return self

    @property
    def periods_per_year(self) -> Decimal:
        return SECONDS_PER_YEAR / Decimal(self.period.total_seconds())

    def fingerprint(self) -> str:
        return hashlib.sha256(self.model_dump_json().encode()).hexdigest()


class EquityPoint(BaseModel):
    """Marked state of the book at ``as_of``; ``gross`` is the absolute notional held."""

    model_config = _Frozen

    as_of: UTCTimestamp
    equity: ExactDecimal
    gross: Nonnegative

    @model_validator(mode="after")
    def validate_point(self) -> Self:
        if self.equity <= 0:
            raise ValueError("an equity curve needs positive equity (ruin ends the series)")
        return self


class FundingFlow(BaseModel):
    """Funding settled on ``key`` at ``at`` (positive = received)."""

    model_config = _Frozen

    key: Text
    at: UTCTimestamp
    amount: ExactDecimal


class BarExtreme(BaseModel):
    """High and low of a bar that opened at ``open_at`` and closed at ``end_at``."""

    model_config = _Frozen

    open_at: UTCTimestamp
    end_at: UTCTimestamp
    high: Positive
    low: Positive

    @model_validator(mode="after")
    def validate_bar(self) -> Self:
        if not self.open_at < self.end_at or self.low > self.high:
            raise ValueError("a bar has a positive duration and low <= high")
        return self


class Metric(BaseModel):
    """A named figure: a value, or ``None`` with the reason it is undefined."""

    model_config = _Frozen

    name: Text
    value: ExactDecimal | None
    undefined_reason: Text | None = None
    unit: Text = "ratio"
    n: Annotated[int, Field(ge=0)] = 0
    reliability: Reliability = "ok"
    definition: Text | None = None

    @model_validator(mode="after")
    def validate_metric(self) -> Self:
        if (self.value is None) == (self.undefined_reason is None):
            raise ValueError("a metric has a value or the reason it is undefined, never both")
        return self


class Interval(BaseModel):
    """Percentile bootstrap interval of one statistic, or why it was not computed."""

    model_config = _Frozen

    statistic: Text
    method: Text
    confidence: Fraction
    resamples: Annotated[int, Field(ge=0)]
    low: ExactDecimal | None
    high: ExactDecimal | None
    point: ExactDecimal | None
    block_length: int | None = None
    seed: int
    discarded: Annotated[int, Field(ge=0)] = 0
    undefined_reason: Text | None = None

    @model_validator(mode="after")
    def validate_interval(self) -> Self:
        defined = self.low is not None and self.high is not None
        if defined == (self.undefined_reason is not None):
            raise ValueError("an interval has bounds or the reason it is undefined")
        if defined and self.low is not None and self.high is not None and self.low > self.high:
            raise ValueError("interval bounds are ordered")
        return self


class Trade(BaseModel):
    """One round trip: from flat to flat (a reversal closes one and opens the next).

    ``gross_pnl`` is at the fills' reference prices before fees and slippage;
    ``net_pnl = gross_pnl - slippage - fees + funding`` is the figure the ledger realizes.
    ``slippage`` is signed: positive is a cost, negative a price better than the reference.
    """

    model_config = _Frozen

    trade_id: Text
    key: Text
    side: Literal["long", "short"]
    opened_at: UTCTimestamp
    closed_at: UTCTimestamp
    quantity: Positive
    entry_price: Positive
    exit_price: Positive
    entry_notional: Positive
    gross_pnl: ExactDecimal
    slippage: ExactDecimal
    fees: Nonnegative
    funding: ExactDecimal
    net_pnl: ExactDecimal
    net_return: ExactDecimal
    mae: Nonnegative
    mfe: Nonnegative
    fills: Annotated[int, Field(ge=2)]
    bars: Annotated[int, Field(ge=0)]
