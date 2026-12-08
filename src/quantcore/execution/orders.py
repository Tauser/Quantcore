"""Simulated orders, their lifecycle events and fills (F5.2).

An order is a hypothesis about what a venue would do, never an instruction to one. The
status vocabulary and the reason codes are closed, so every refusal, cancellation and
expiry is explained. A fill carries the reference it was priced from, the liquidity side
and the model that produced it, and is known only from the availability of its bar.
"""

import hashlib
from datetime import datetime
from decimal import Decimal
from typing import Annotated, Literal, Self

from pydantic import AfterValidator, BaseModel, ConfigDict, model_validator

from quantcore.domain.ohlcv import ExactDecimal, UTCTimestamp
from quantcore.execution.model import OrderType, Side
from quantcore.risk.contracts import Hash, Nonnegative, Positive, Text, series_key

_Frozen = ConfigDict(frozen=True, extra="forbid", strict=True)

type OrderStatus = Literal[
    "pending", "working", "partially_filled", "filled", "canceled", "rejected", "expired"
]
type Liquidity = Literal["taker", "maker"]
TERMINAL: frozenset[str] = frozenset({"filled", "canceled", "rejected", "expired"})

REJECT_REASONS = frozenset(
    {
        "type_disabled",
        "spec_missing",
        "tick_violation",
        "lot_violation",
        "below_minimum",
        "below_min_notional",
        "risk_approval_missing",
        "approval_not_yet_known",
        "exceeds_approval",
        "self_cross",
        "parent_unknown",
        "bracket_mismatch",
        "reduce_only_without_position",
        "expiry_not_after_submission",
    }
)
CANCEL_REASONS = frozenset(
    {
        "requested",
        "oco_sibling",
        "parent_canceled",
        "protective_exit",
        "ioc_remainder",
        "liquidated",
        "short_not_permitted",
        "nothing_to_reduce",
        "insufficient_cash",
        "insufficient_margin",
        "price_protection",
    }
)
EXPIRE_REASONS = frozenset({"expired"})
REASONS = REJECT_REASONS | CANCEL_REASONS | EXPIRE_REASONS


def _reason(value: str) -> str:
    if value not in REASONS:
        raise ValueError(f"undeclared order reason code: {value}")
    return value


Reason = Annotated[str, AfterValidator(_reason)]


class Order(BaseModel):
    """One simulated order; ``order_id`` is the idempotency key chosen by the caller."""

    model_config = _Frozen

    order_id: Text
    venue: Text
    market: Text
    instrument: Text
    side: Side
    type: OrderType
    quantity: Positive
    limit_price: Positive | None = None
    stop_price: Positive | None = None
    time_in_force: Literal["gtc", "ioc"] = "gtc"
    expires_at: UTCTimestamp | None = None
    reduce_only: bool = False
    submitted_at: UTCTimestamp
    price_protection: Positive | None = None
    risk_decision_id: Hash | None = None
    oco_group: Text | None = None
    parent_id: Text | None = None

    @model_validator(mode="after")
    def validate_order(self) -> Self:
        if (self.limit_price is not None) != (self.type == "limit"):
            raise ValueError("only a limit order carries a limit price, and it must")
        if (self.stop_price is not None) != (self.type == "stop"):
            raise ValueError("only a stop order carries a stop price, and it must")
        if self.price_protection is not None and (self.type != "market" or self.reduce_only):
            raise ValueError("price protection belongs to a market entry order")
        if self.parent_id == self.order_id:
            raise ValueError("an order cannot be its own parent")
        if self.parent_id is not None and not self.reduce_only:
            raise ValueError("a child order only reduces the position of its parent")
        if self.time_in_force == "ioc" and self.expires_at is not None:
            raise ValueError("an immediate-or-cancel order has no expiry")
        return self

    @property
    def key(self) -> str:
        return series_key(self.venue, self.market, self.instrument)

    def fingerprint(self) -> str:
        return hashlib.sha256(self.model_dump_json().encode()).hexdigest()


class OrderEvent(BaseModel):
    model_config = _Frozen

    order_id: Text
    at: UTCTimestamp
    status: OrderStatus
    reason: Reason | None = None
    quantity: Nonnegative = Decimal(0)


class Fill(BaseModel):
    """A simulated execution priced from ``reference_price`` under the model."""

    model_config = _Frozen

    fill_id: Text
    order_id: Text
    venue: Text
    market: Text
    instrument: Text
    side: Side
    quantity: Positive
    price: Positive
    reference_price: Positive
    liquidity: Liquidity
    fee: Nonnegative
    filled_at: UTCTimestamp
    known_at: UTCTimestamp
    bar_open_at: UTCTimestamp
    risk_decision_id: Hash | None = None
    model_fingerprint: Hash
    notes: tuple[Text, ...] = ()

    @model_validator(mode="after")
    def validate_fill(self) -> Self:
        if not self.bar_open_at < self.filled_at <= self.known_at:
            raise ValueError("a fill happens inside its bar and is known after it")
        return self

    @property
    def key(self) -> str:
        return series_key(self.venue, self.market, self.instrument)

    @property
    def signed_quantity(self) -> Decimal:
        return self.quantity if self.side == "buy" else -self.quantity

    @property
    def slippage_cost(self) -> ExactDecimal:
        return self.quantity * abs(self.price - self.reference_price)


class OrderReport(BaseModel):
    """Snapshot of one order: state, executed quantity, costs and its event history."""

    model_config = _Frozen

    order: Order
    status: OrderStatus
    filled: Nonnegative
    remaining: Nonnegative
    average_price: Positive | None
    fees: Nonnegative
    queue_blocked_bars: int
    events: tuple[OrderEvent, ...]

    def last_event_at(self) -> datetime:
        return self.events[-1].at
