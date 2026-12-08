"""Circuit breaker of the Risk Engine: explicit transitions, reasons and recovery.

``armed`` admits decisions; ``tripped`` rejects every intent until an explicit reset;
``recovering`` admits at a reduced size for a declared number of admitted decisions
and then returns to ``armed``. A trip during recovery trips again. Only ``reset``
leaves ``tripped``, and it is refused while the drawdown stays above the policy's
reset level: no signal, however strong, can bypass it. Transitions are pure
functions over a serialisable state, so a restart resumes from the persisted state.
"""

import hashlib
from datetime import datetime
from decimal import Decimal
from typing import Annotated, Literal, Self

from pydantic import BaseModel, ConfigDict, Field, model_validator

from quantcore.domain.ohlcv import UTCTimestamp
from quantcore.risk.contracts import RiskPolicy, Text

type BreakerStatus = Literal["armed", "tripped", "recovering"]
_Frozen = ConfigDict(frozen=True, extra="forbid", strict=True)
_ALLOWED = frozenset(
    {
        ("armed", "tripped"),
        ("tripped", "recovering"),
        ("recovering", "armed"),
        ("recovering", "tripped"),
    }
)


class Transition(BaseModel):
    model_config = _Frozen

    at: UTCTimestamp
    source: BreakerStatus
    target: BreakerStatus
    reason: Text


class BreakerState(BaseModel):
    """Serialisable breaker state with the full transition history."""

    model_config = _Frozen

    version: Literal["1"] = "1"
    status: BreakerStatus
    since: UTCTimestamp
    reasons: tuple[Text, ...] = ()
    consecutive_failures: Annotated[int, Field(ge=0)] = 0
    recovery_remaining: Annotated[int, Field(ge=0)] = 0
    transitions: tuple[Transition, ...] = ()

    @model_validator(mode="after")
    def validate_state(self) -> Self:
        if (self.status == "tripped") != bool(self.reasons):
            raise ValueError("only a tripped breaker carries trip reasons")
        if (self.status == "recovering") != (self.recovery_remaining > 0):
            raise ValueError("only a recovering breaker has recovery decisions left")
        if self.transitions:
            last = self.transitions[-1]
            if last.target != self.status or last.at != self.since:
                raise ValueError("the last transition must lead to the current status")
        times = [item.at for item in self.transitions]
        if times != sorted(times):
            raise ValueError("transitions must be ordered in time")
        previous: BreakerStatus = "armed"
        for item in self.transitions:
            if item.source != previous or (item.source, item.target) not in _ALLOWED:
                raise ValueError("transition history is not a valid chain")
            if item.target == "recovering" and not item.reason.startswith("reset:"):
                raise ValueError("only an explicit reset leads to recovery")
            previous = item.target
        return self

    def fingerprint(self) -> str:
        return hashlib.sha256(self.model_dump_json().encode()).hexdigest()


def initial(at: datetime) -> BreakerState:
    return BreakerState(status="armed", since=at)


def _move(
    state: BreakerState, at: datetime, target: BreakerStatus, reason: str, **fields: object
) -> BreakerState:
    if at < state.since:
        raise ValueError("breaker transitions cannot go back in time")
    step = Transition(at=at, source=state.status, target=target, reason=reason)
    data = state.model_dump() | {"status": target, "since": at} | fields
    data["transitions"] = (*state.transitions, step)
    return BreakerState.model_validate(data)


def trip(state: BreakerState, at: datetime, reason: str) -> BreakerState:
    """Trip (or add a reason to a tripped breaker); recovery is discarded."""

    if at < state.since:
        raise ValueError("breaker transitions cannot go back in time")
    if state.status == "tripped":
        if reason in state.reasons:
            return state
        return state.model_copy(update={"reasons": (*state.reasons, reason)})
    return _move(state, at, "tripped", reason, reasons=(reason,), recovery_remaining=0)


def record_failure(
    state: BreakerState, policy: RiskPolicy, at: datetime, reason: str
) -> BreakerState:
    """Count a failed evaluation (unavailable input or state); trip at the limit."""

    if at < state.since:
        raise ValueError("breaker transitions cannot go back in time")
    failures = state.consecutive_failures + 1
    counted = state.model_copy(update={"consecutive_failures": failures})
    if failures >= policy.max_consecutive_failures:
        return trip(counted, at, f"consecutive_failures:{reason}")
    return counted


def record_success(state: BreakerState) -> BreakerState:
    if state.consecutive_failures == 0:
        return state
    return state.model_copy(update={"consecutive_failures": 0})


def reset(
    state: BreakerState, policy: RiskPolicy, at: datetime, operator: str, drawdown: Decimal
) -> BreakerState:
    """Explicit reset to ``recovering``; refused unless tripped and drawdown recovered.

    ``drawdown`` must come from the valuation of the hypothetical book: use
    ``quantcore.risk.engine.reset_breaker``, which computes it from the portfolio and
    the market snapshot instead of trusting a caller value.
    """

    if (
        not isinstance(drawdown, Decimal)
        or isinstance(drawdown, bool)
        or not drawdown.is_finite()
        or not 0 <= drawdown <= 1
    ):
        raise ValueError("drawdown must be an exact Decimal in [0, 1]")
    if not operator.strip():
        raise ValueError("a reset needs an operator reason")
    if state.status != "tripped":
        raise ValueError("only a tripped breaker can be reset")
    if drawdown >= policy.reset_drawdown:
        raise ValueError("reset refused: drawdown has not recovered below the reset level")
    return _move(
        state,
        at,
        "recovering",
        f"reset:{operator}",
        reasons=(),
        consecutive_failures=0,
        recovery_remaining=policy.recovery_decisions,
    )


def advance_recovery(state: BreakerState, at: datetime) -> BreakerState:
    """One admitted decision during recovery; the last one re-arms the breaker."""

    if state.status != "recovering":
        return state
    if state.recovery_remaining > 1:
        return state.model_copy(update={"recovery_remaining": state.recovery_remaining - 1})
    return _move(state, at, "armed", "recovered", recovery_remaining=0)
