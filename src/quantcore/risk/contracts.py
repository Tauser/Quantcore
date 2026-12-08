"""Versioned contracts of the Risk Engine: policy, hypothetical book and inputs.

Every quantity is an exact Decimal; fractions are shares of equity unless named
otherwise. The policy defaults are conservative simulation settings, not a personal
financial profile or a recommendation to commit real capital.
"""

import hashlib
from datetime import timedelta
from decimal import Decimal
from typing import Annotated, Literal, Self

from pydantic import AfterValidator, BaseModel, ConfigDict, Field, model_validator

from quantcore.domain.ohlcv import ExactDecimal, UTCTimestamp

POLICY_VERSION = "1"
_Frozen = ConfigDict(frozen=True, extra="forbid", strict=True)

type Settlement = Literal["asset", "margin"]


def _nonblank(value: str) -> str:
    if not value.strip():
        raise ValueError("risk text fields must be nonblank")
    return value


def _positive(value: Decimal) -> Decimal:
    if value <= 0:
        raise ValueError("value must be positive")
    return value


def _nonnegative(value: Decimal) -> Decimal:
    if value < 0:
        raise ValueError("value must be nonnegative")
    return value


def _fraction(value: Decimal) -> Decimal:
    if not 0 < value <= 1:
        raise ValueError("fraction must lie in (0, 1]")
    return value


def _rate(value: Decimal) -> Decimal:
    if not 0 <= value < 1:
        raise ValueError("rate must lie in [0, 1)")
    return value


def _correlation(value: Decimal) -> Decimal:
    if not -1 <= value <= 1:
        raise ValueError("correlation must lie in [-1, 1]")
    return value


Text = Annotated[str, AfterValidator(_nonblank)]
Positive = Annotated[ExactDecimal, AfterValidator(_positive)]
Nonnegative = Annotated[ExactDecimal, AfterValidator(_nonnegative)]
Fraction = Annotated[ExactDecimal, AfterValidator(_fraction)]
Rate = Annotated[ExactDecimal, AfterValidator(_rate)]
Correlation = Annotated[ExactDecimal, AfterValidator(_correlation)]
Hash = Annotated[str, Field(min_length=64, max_length=64)]


def _hash(model: BaseModel) -> str:
    return hashlib.sha256(model.model_dump_json().encode()).hexdigest()


def series_key(venue: str, market: str, instrument: str) -> str:
    return f"{venue}|{market}|{instrument}"


class RiskPolicy(BaseModel):
    """Versioned limits; exposures are fractions of equity, rates are per side."""

    model_config = _Frozen

    version: Literal["1"] = "1"
    name: Text = "simulation-conservative"
    risk_per_trade: Fraction = Decimal("0.0025")
    max_instrument_exposure: Fraction = Decimal("0.10")
    max_market_exposure: Fraction = Decimal("0.50")
    max_leverage: Positive = Decimal("1")
    max_correlated_exposure: Fraction = Decimal("0.20")
    correlation_threshold: Fraction = Decimal("0.7")
    missing_correlation: Literal["assume_one", "abstain"] = "assume_one"
    max_volatility: Fraction = Decimal("0.05")
    max_drawdown: Fraction = Decimal("0.10")
    reset_drawdown: Fraction = Decimal("0.05")
    max_consecutive_failures: Annotated[int, Field(ge=1)] = 3
    recovery_decisions: Annotated[int, Field(ge=1)] = 5
    recovery_size_fraction: Fraction = Decimal("0.5")
    fee_rate: Rate = Decimal("0.001")
    slippage_rate: Rate = Decimal("0.0005")
    stop_gap_rate: Rate = Decimal("0.002")
    entry_gap_rate: Rate = Decimal("0.01")
    min_reward_to_risk: Positive = Decimal("1")
    max_entry_deviation: Fraction = Decimal("0.01")
    max_input_age: Annotated[timedelta, Field(gt=timedelta(0))] = timedelta(seconds=60)
    require_book: bool = True
    max_spread_rate: Rate = Decimal("0.001")
    max_depth_share: Fraction = Decimal("0.10")
    allow_short: bool = True

    @model_validator(mode="after")
    def validate_policy(self) -> Self:
        if not self.reset_drawdown < self.max_drawdown:
            raise ValueError("reset drawdown must be below the drawdown limit")
        if self.risk_per_trade > self.max_instrument_exposure:
            raise ValueError("risk per trade cannot exceed the instrument exposure limit")
        if self.max_instrument_exposure > self.max_market_exposure:
            raise ValueError("instrument exposure limit cannot exceed the market limit")
        if self.max_market_exposure > self.max_leverage:
            raise ValueError("market exposure limit cannot exceed the leverage limit")
        return self

    def fingerprint(self) -> str:
        return _hash(self)


class InstrumentSpec(BaseModel):
    """Tick, lot and minimums declared for an instrument (simulation premise)."""

    model_config = _Frozen

    venue: Text
    market: Text
    instrument: Text
    settlement: Settlement
    tick_size: Positive
    lot_size: Positive
    min_quantity: Positive
    min_notional: Nonnegative
    source: Text

    @model_validator(mode="after")
    def validate_spec(self) -> Self:
        if self.min_quantity < self.lot_size or self.min_quantity % self.lot_size != 0:
            raise ValueError("minimum quantity must be a positive multiple of the lot")
        return self

    @property
    def key(self) -> str:
        return series_key(self.venue, self.market, self.instrument)


class Position(BaseModel):
    """Hypothetical open position; quantity is signed (negative is short)."""

    model_config = _Frozen

    venue: Text
    market: Text
    instrument: Text
    quantity: ExactDecimal
    entry_price: Positive
    opened_at: UTCTimestamp
    reference: Text

    @model_validator(mode="after")
    def validate_position(self) -> Self:
        if self.quantity == 0:
            raise ValueError("an open position has a nonzero quantity")
        return self

    @property
    def key(self) -> str:
        return series_key(self.venue, self.market, self.instrument)


class Portfolio(BaseModel):
    """Hypothetical cash, positions and high-water mark at ``as_of``."""

    model_config = _Frozen

    as_of: UTCTimestamp
    currency: Text
    cash: ExactDecimal
    peak_equity: Positive
    positions: tuple[Position, ...] = ()

    @model_validator(mode="after")
    def validate_portfolio(self) -> Self:
        keys = [item.key for item in self.positions]
        if len(set(keys)) != len(keys):
            raise ValueError("one net position per instrument")
        if any(item.opened_at > self.as_of for item in self.positions):
            raise ValueError("a position cannot open after the portfolio cutoff")
        return self

    def fingerprint(self) -> str:
        """Content hash independent of the order positions were listed in."""

        ordered = sorted(self.positions, key=lambda item: item.key)
        return _hash(self.model_copy(update={"positions": tuple(ordered)}))

    def position(self, key: str) -> Position | None:
        return next((item for item in self.positions if item.key == key), None)


class Observed(BaseModel):
    """Common identity and visibility of a market input."""

    model_config = _Frozen

    venue: Text
    market: Text
    instrument: Text
    observed_at: UTCTimestamp
    available_at: UTCTimestamp
    source: Text

    @model_validator(mode="after")
    def validate_observed(self) -> Self:
        if self.available_at < self.observed_at:
            raise ValueError("an input cannot be available before it is observed")
        return self

    @property
    def key(self) -> str:
        return series_key(self.venue, self.market, self.instrument)


class Mark(Observed):
    price: Positive


class BookState(Observed):
    """Visible spread over mid and depth (quote notional) on the side to be consumed."""

    spread_rate: Nonnegative
    depth_notional: Nonnegative


class Volatility(Observed):
    """Return dispersion over ``horizon`` estimated by ``method`` (a fraction)."""

    value: Nonnegative
    horizon: Annotated[timedelta, Field(gt=timedelta(0))]
    method: Text


class CorrelationReading(BaseModel):
    model_config = _Frozen

    left: Text
    right: Text
    value: Correlation
    window_end: UTCTimestamp
    available_at: UTCTimestamp
    method: Text

    @model_validator(mode="after")
    def validate_reading(self) -> Self:
        if self.left == self.right:
            raise ValueError("a correlation reading needs two distinct series")
        if self.available_at < self.window_end:
            raise ValueError("a correlation cannot be available before its window ends")
        return self


class MarketSnapshot(BaseModel):
    """Marks, book states, volatilities, correlations and specs visible at ``as_of``."""

    model_config = _Frozen

    as_of: UTCTimestamp
    specs: tuple[InstrumentSpec, ...] = ()
    marks: tuple[Mark, ...] = ()
    books: tuple[BookState, ...] = ()
    volatilities: tuple[Volatility, ...] = ()
    correlations: tuple[CorrelationReading, ...] = ()

    @model_validator(mode="after")
    def validate_snapshot(self) -> Self:
        for name, items in (
            ("specs", self.specs),
            ("marks", self.marks),
            ("books", self.books),
            ("volatilities", self.volatilities),
        ):
            keys = [item.key for item in items]
            if len(set(keys)) != len(keys):
                raise ValueError(f"duplicate {name} for one instrument")
        pairs = [frozenset((item.left, item.right)) for item in self.correlations]
        if len(set(pairs)) != len(pairs):
            raise ValueError("duplicate correlation for one pair")
        return self

    def fingerprint(self) -> str:
        """Content hash independent of the order inputs were listed in."""

        ordered = self.model_copy(
            update={
                "specs": tuple(sorted(self.specs, key=lambda item: item.key)),
                "marks": tuple(sorted(self.marks, key=lambda item: item.key)),
                "books": tuple(sorted(self.books, key=lambda item: item.key)),
                "volatilities": tuple(sorted(self.volatilities, key=lambda item: item.key)),
                "correlations": tuple(
                    sorted(self.correlations, key=lambda item: sorted((item.left, item.right)))
                ),
            }
        )
        return _hash(ordered)

    def spec(self, key: str) -> InstrumentSpec | None:
        return next((item for item in self.specs if item.key == key), None)

    def mark(self, key: str) -> Mark | None:
        return next((item for item in self.marks if item.key == key), None)

    def book(self, key: str) -> BookState | None:
        return next((item for item in self.books if item.key == key), None)

    def volatility(self, key: str) -> Volatility | None:
        return next((item for item in self.volatilities if item.key == key), None)

    def correlation(self, left: str, right: str) -> CorrelationReading | None:
        pair = frozenset((left, right))
        return next(
            (item for item in self.correlations if frozenset((item.left, item.right)) == pair),
            None,
        )
