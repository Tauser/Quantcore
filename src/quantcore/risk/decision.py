"""Versioned output of the Risk Engine: approve, reduce, reject or abstain.

``approve`` admits the size the risk budget asks for; ``reduce`` admits a smaller
size because a declared limit binds; ``reject`` refuses an evaluable intent; and
``abstain`` refuses because inputs or state are unusable. Every outcome carries
closed-vocabulary reasons, the limits evaluated, the policy version and fingerprint,
the identities of the inputs and the breaker state after the decision. The exposure
after the decision is simulated: no order exists or is implied.
"""

import hashlib
from decimal import Decimal
from typing import Annotated, Literal, Self

from pydantic import AfterValidator, BaseModel, ConfigDict, Field, model_validator

from quantcore.domain.ohlcv import ExactDecimal, UTCTimestamp
from quantcore.risk.breaker import BreakerState
from quantcore.risk.contracts import Hash, Text

CONTRACT_VERSION = "1"
_Frozen = ConfigDict(frozen=True, extra="forbid", strict=True)

type Outcome = Literal["approve", "reduce", "reject", "abstain"]
type Direction = Literal["long", "short"]

LIMITS = (
    "risk_budget",
    "instrument_exposure",
    "market_exposure",
    "leverage",
    "correlated_exposure",
    "cash",
    "book_depth",
    "breaker_recovering",
)
APPROVE_REASONS = frozenset({"within_limits"})
REDUCE_REASONS = frozenset({"reduced"})
REJECT_REASONS = frozenset(
    {
        "breaker_tripped",
        "drawdown_limit",
        "equity_nonpositive",
        "strategy_conflict",
        "fusion_blocked",
        "short_not_permitted",
        "opposes_open_position",
        "volatility_limit",
        "book_fragile",
        "invalid_references",
        "reward_to_risk",
        "invalidated_by_mark",
        "entry_far_from_mark",
        "limit_exhausted",
        "below_minimum",
    }
)
ABSTAIN_REASONS = frozenset(
    {
        "intent_not_signal",
        "intent_expired",
        "input_not_visible",
        "state_stale",
        "instrument_unspecified",
        "mark_missing",
        "mark_stale",
        "book_missing",
        "book_stale",
        "volatility_missing",
        "volatility_stale",
        "correlation_missing",
    }
)
_DETAILED = frozenset({"reduced", "limit_exhausted"})
_KEYED = frozenset(
    {
        "instrument_unspecified",
        "mark_missing",
        "mark_stale",
        "book_missing",
        "book_stale",
        "volatility_missing",
        "volatility_stale",
        "correlation_missing",
    }
)
REASONS = APPROVE_REASONS | REDUCE_REASONS | REJECT_REASONS | ABSTAIN_REASONS
NOTES = (
    "simulated admissibility only: no order is created, routed or executed",
    "stops do not guarantee execution: loss assumes a declared gap beyond the stop",
    "costs, slippage and gaps are premises of the policy, not measured fills",
    "policy defaults are conservative simulation settings, not financial advice",
    "the strategy score never changes size or admissibility",
)


def _reason(value: str) -> str:
    base, _, detail = value.partition(":")
    if base not in REASONS or (":" in value and not detail.strip()):
        raise ValueError(f"undeclared risk reason code: {value}")
    if base in _DETAILED and detail not in LIMITS:
        raise ValueError(f"{base} must name a declared limit")
    if base == "book_fragile" and detail not in ("spread", "depth"):
        raise ValueError("book_fragile names spread or depth")
    if base not in _KEYED | _DETAILED | {"book_fragile"} and detail:
        raise ValueError(f"{base} takes no detail")
    return value


ReasonCode = Annotated[str, AfterValidator(_reason)]


def reason_base(code: str) -> str:
    return code.partition(":")[0]


class LimitCheck(BaseModel):
    """One limit at the evaluated size: cap in quantity and the value it leads to."""

    model_config = _Frozen

    name: Text
    limit: ExactDecimal
    value: ExactDecimal
    unit: Text
    max_quantity: ExactDecimal
    passed: bool
    binding: bool


class Exposure(BaseModel):
    """Simulated exposure: signed notionals at mark (new position at entry)."""

    model_config = _Frozen

    equity: ExactDecimal
    cash: ExactDecimal
    gross: ExactDecimal
    net: ExactDecimal
    leverage: ExactDecimal
    drawdown: ExactDecimal
    by_instrument: tuple[tuple[str, ExactDecimal], ...]
    by_market_gross: tuple[tuple[str, ExactDecimal], ...]


class Sizing(BaseModel):
    """Conservatively rounded references and per-unit premises of the size."""

    model_config = _Frozen

    entry: ExactDecimal
    max_entry_price: ExactDecimal
    stop: ExactDecimal
    target: ExactDecimal
    stop_fill: ExactDecimal
    loss_per_unit: ExactDecimal
    reward_per_unit: ExactDecimal
    reward_to_risk: ExactDecimal
    risk_budget: ExactDecimal
    requested_quantity: ExactDecimal
    approved_quantity: ExactDecimal
    notional: ExactDecimal
    estimated_costs: ExactDecimal
    potential_loss: ExactDecimal


class RiskDecision(BaseModel):
    model_config = _Frozen

    contract_version: Literal["1"] = "1"
    as_of: UTCTimestamp
    outcome: Outcome
    reason_codes: Annotated[tuple[ReasonCode, ...], Field(min_length=1)]
    policy_version: Text
    policy_fingerprint: Hash
    intent_id: Hash
    strategy: Text
    venue: Text
    market: Text
    instrument: Text
    direction: Direction | None
    portfolio_fingerprint: Hash
    market_fingerprint: Hash
    breaker_before: Hash
    sizing: Sizing | None = None
    limits: tuple[LimitCheck, ...] = ()
    exposure_after: Exposure | None = None
    breaker_after: BreakerState
    assumptions: tuple[Text, ...] = ()
    explanation: Text
    notes: tuple[str, ...] = NOTES

    @model_validator(mode="after")
    def validate_decision(self) -> Self:
        bases = {reason_base(code) for code in self.reason_codes}
        if len(set(self.reason_codes)) != len(self.reason_codes):
            raise ValueError("risk reason codes must be unique")
        expected = {
            "approve": APPROVE_REASONS,
            "reduce": REDUCE_REASONS,
            "reject": REJECT_REASONS,
            "abstain": ABSTAIN_REASONS,
        }[self.outcome]
        if not bases <= expected:
            raise ValueError(f"{self.outcome} reasons must come from its vocabulary")
        admitted = self.outcome in ("approve", "reduce")
        if admitted:
            if self.sizing is None or self.exposure_after is None or self.direction is None:
                raise ValueError("an admitted intent needs sizing, direction and exposure")
            approved = self.sizing.approved_quantity
            if approved <= 0 or not self.limits or not all(item.passed for item in self.limits):
                raise ValueError("an admitted size is positive and passes every limit")
            binding = {f"reduced:{item.name}" for item in self.limits if item.binding}
            if self.outcome == "reduce" and binding != set(self.reason_codes):
                raise ValueError("reduce reasons are exactly the binding limits")
            if self.outcome == "approve" and binding:
                raise ValueError("approve has no binding limit")
            if self.sizing.potential_loss != approved * self.sizing.loss_per_unit:
                raise ValueError("potential loss is the approved size times the unit loss")
            if self.outcome == "approve" and approved != self.sizing.requested_quantity:
                raise ValueError("approve admits exactly the requested size")
            if self.outcome == "reduce" and not approved < self.sizing.requested_quantity:
                raise ValueError("reduce admits less than the requested size")
            if self.breaker_after.status == "tripped":
                raise ValueError("a tripped breaker admits nothing")
        else:
            if self.exposure_after is not None:
                raise ValueError("only an admitted intent changes the simulated exposure")
            if self.sizing is not None and self.sizing.approved_quantity != 0:
                raise ValueError("a refused intent has no approved quantity")
        if self.outcome == "abstain" and self.limits:
            raise ValueError("an abstention evaluates no limit")
        return self

    @property
    def approved_quantity(self) -> Decimal:
        return Decimal(0) if self.sizing is None else self.sizing.approved_quantity

    @property
    def decision_id(self) -> str:
        """Content hash: identical inputs, state and policy give the identical id."""

        return hashlib.sha256(self.model_dump_json().encode()).hexdigest()
