"""Composition of named rule checks into the conditions of a decision."""

from dataclasses import dataclass

from quantcore.strategy.contracts import Condition


@dataclass(frozen=True, slots=True)
class Check:
    """A named check and the no-signal reason it gives when a required one fails."""

    name: str
    satisfied: bool
    detail: str
    reason: str = "conditions_not_met"
    required: bool = True


@dataclass(frozen=True, slots=True)
class Outcome:
    """All checks in declared order; met only when every required check holds."""

    conditions: tuple[Condition, ...]
    met: bool
    reasons: tuple[str, ...]


def all_of(*checks: Check) -> Outcome:
    """Conjunction of checks; reasons are the distinct ones of failed required checks."""

    names = [check.name for check in checks]
    if not checks or len(set(names)) != len(names):
        raise ValueError("a rule composes at least one uniquely named check")
    failed = [check for check in checks if check.required and not check.satisfied]
    return Outcome(
        conditions=tuple(
            Condition(
                name=check.name,
                satisfied=check.satisfied,
                required=check.required,
                detail=check.detail,
            )
            for check in checks
        ),
        met=not failed,
        reasons=tuple(dict.fromkeys(check.reason for check in failed)),
    )


def any_of(name: str, reason: str, *checks: Check) -> Check:
    """Disjunction folded into one check whose detail lists every alternative."""

    if not checks:
        raise ValueError("a disjunction needs at least one alternative")
    return Check(
        name=name,
        satisfied=any(check.satisfied for check in checks),
        detail=" | ".join(f"{check.name}={check.satisfied}: {check.detail}" for check in checks),
        reason=reason,
    )
