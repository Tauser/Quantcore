"""Versioned premises of the execution simulator (F5.2).

Every number here is a declared simulation premise, not a measured venue behavior.
The defaults are conservative on purpose: a visible book never guarantees a fill, the
queue position of a resting limit order is unknown, so a limit fills only when price
trades through it, and an ambiguous candle is resolved against the portfolio. Nothing
here creates, routes or executes a real order.
"""

import hashlib
from datetime import timedelta
from decimal import ROUND_HALF_EVEN, Context, Decimal
from typing import Annotated, Literal, Self

from pydantic import BaseModel, ConfigDict, Field, model_validator

from quantcore.risk.contracts import Fraction, Nonnegative, Rate, Text

MODEL_VERSION = "1"
CONTEXT = Context(prec=60, rounding=ROUND_HALF_EVEN)
_Frozen = ConfigDict(frozen=True, extra="forbid", strict=True)

type OrderType = Literal["market", "limit", "stop"]
type Side = Literal["buy", "sell"]
type IntrabarPolicy = Literal["adverse", "favorable"]

ORDER_TYPES: tuple[OrderType, ...] = ("market", "limit", "stop")
HYPOTHESES: dict[str, str] = {
    "market": (
        "fills at the open of the first bar that starts after activation, plus half "
        "spread, slippage and impact; takes at most a share of the bar volume"
    ),
    "limit": (
        "never better than its price; rests at an unknown queue position, so it fills "
        "only after price trades through it by the penetration rate; a limit already "
        "marketable at the open fills as taker at its own price"
    ),
    "stop": (
        "stop-market: triggers when the bar range reaches the stop and fills at the "
        "stop or at the open when the bar gaps through it, plus costs; the remainder "
        "behaves as a market order"
    ),
}


class ExecutionModel(BaseModel):
    """Latency, fees, slippage, liquidity, intrabar policy and margin premises."""

    model_config = _Frozen

    version: Literal["1"] = "1"
    name: Text = "conservative-bar-execution"
    latency: Annotated[timedelta, Field(ge=timedelta(0))] = timedelta(seconds=1)
    taker_fee_rate: Rate = Decimal("0.001")
    maker_fee_rate: Rate = Decimal("0.001")
    half_spread_rate: Rate = Decimal("0.0005")
    slippage_rate: Rate = Decimal("0.0005")
    impact_rate: Nonnegative = Decimal("0.1")
    max_participation: Fraction = Decimal("0.1")
    max_book_share: Fraction = Decimal("0.1")
    limit_penetration_rate: Rate = Decimal("0.0001")
    intrabar: IntrabarPolicy = "adverse"
    enabled_types: Annotated[tuple[OrderType, ...], Field(min_length=1)] = ORDER_TYPES
    initial_margin_rate: Fraction = Decimal("0.1")
    maintenance_margin_rate: Rate = Decimal("0.005")
    liquidation_fee_rate: Rate = Decimal("0.005")

    @model_validator(mode="after")
    def validate_model(self) -> Self:
        if len(set(self.enabled_types)) != len(self.enabled_types):
            raise ValueError("enabled order types are unique")
        if self.limit_penetration_rate <= 0:
            raise ValueError("a limit needs a positive penetration: touching is not a fill")
        if not 0 < self.maintenance_margin_rate < self.initial_margin_rate:
            raise ValueError("maintenance margin must lie in (0, initial margin)")
        return self

    @property
    def conservative(self) -> bool:
        """Only the adverse intrabar policy is a conservative result."""

        return self.intrabar == "adverse"

    def fingerprint(self) -> str:
        return hashlib.sha256(self.model_dump_json().encode()).hexdigest()
