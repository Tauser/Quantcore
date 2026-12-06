"""Versioned resolution of simultaneous decisions for one series and cutoff."""

from collections.abc import Sequence
from typing import Literal

from pydantic import BaseModel, ConfigDict

from quantcore.domain.ohlcv import UTCTimestamp
from quantcore.strategy.contracts import Direction, StrategyDecision
from quantcore.strategy.registry import StrategyRegistry

type ResolutionStatus = Literal["selected", "no_signal", "conflict"]
type ResolutionReason = Literal[
    "consensus", "priority_override", "opposing_directions", "priority_tie", "no_signals"
]
_Frozen = ConfigDict(frozen=True, extra="forbid", strict=True)


class ConflictPolicy(BaseModel):
    """``abstain`` refuses opposing signals; ``priority`` lets a strictly higher one win."""

    model_config = _Frozen

    version: Literal["1"] = "1"
    mode: Literal["abstain", "priority"] = "abstain"


class Resolution(BaseModel):
    """Selected decision (if any) among the signals of one series at one cutoff."""

    model_config = _Frozen

    policy: ConflictPolicy
    instrument: str
    market: str
    as_of: UTCTimestamp
    status: ResolutionStatus
    direction: Direction | None
    selected: str | None
    strategy: str | None
    considered: tuple[str, ...]
    reason: ResolutionReason


def resolve(
    registry: StrategyRegistry,
    decisions: Sequence[StrategyDecision],
    policy: ConflictPolicy | None = None,
) -> Resolution:
    """Pick one signal by priority; never average directions or merge references.

    Decisions must share series and cutoff. Ties on priority break by name and
    version only when directions agree; opposing signals with equal top priority are
    always a conflict.
    """

    policy = policy or ConflictPolicy()
    if not decisions:
        raise ValueError("nothing to resolve")
    first = decisions[0]
    identity = (first.venue, first.market, first.instrument, first.step, first.as_of)
    if any((d.venue, d.market, d.instrument, d.step, d.as_of) != identity for d in decisions):
        raise ValueError("decisions must share venue, market, instrument, step and cutoff")
    ids = [d.decision_id for d in decisions]
    if len(set(ids)) != len(ids):
        raise ValueError("duplicate decision submitted for resolution")

    def rank(decision: StrategyDecision) -> tuple[int, str, str]:
        definition = registry.get(decision.strategy, decision.strategy_version).definition
        return definition.priority, definition.name, definition.version

    signals = sorted((d for d in decisions if d.status == "signal"), key=rank)
    base = {
        "policy": policy,
        "instrument": first.instrument,
        "market": first.market,
        "as_of": first.as_of,
        "considered": tuple(sorted(ids)),
    }
    none = {"direction": None, "selected": None, "strategy": None}
    if not signals:
        return Resolution.model_validate(
            base | none | {"status": "no_signal", "reason": "no_signals"}
        )
    top = signals[0]
    directions = {d.direction for d in signals}
    if len(directions) == 1:
        reason: ResolutionReason = "consensus"
    elif policy.mode == "abstain":
        return Resolution.model_validate(
            base | none | {"status": "conflict", "reason": "opposing_directions"}
        )
    elif any(rank(d)[0] == rank(top)[0] and d.direction != top.direction for d in signals):
        return Resolution.model_validate(
            base | none | {"status": "conflict", "reason": "priority_tie"}
        )
    else:
        reason = "priority_override"
    return Resolution.model_validate(
        base
        | {
            "status": "selected",
            "direction": top.direction,
            "selected": top.decision_id,
            "strategy": f"{top.strategy}@{top.strategy_version}",
            "reason": reason,
        }
    )
