"""Selection among trials (F6.1): hard gates, Pareto front, then mean rank.

Candidates failing a gate (or the sample-size rule) are never selected. Among the feasible
ones the non-dominated set over *all* objectives is kept, and the member with the lowest
mean rank across the objectives wins; ties go to the lexicographically smallest point, so
the choice is a pure function of the records. When nothing is feasible the selection is
empty: the absence of a robust candidate is a result, not something to force.
"""

from collections.abc import Sequence
from decimal import Decimal, localcontext

from pydantic import BaseModel, ConfigDict

from quantcore.execution.model import CONTEXT
from quantcore.optimization.contracts import ObjectiveSpec, TrialRecord
from quantcore.risk.contracts import Hash, Text

_Frozen = ConfigDict(frozen=True, extra="forbid", strict=True)


class Selection(BaseModel):
    model_config = _Frozen

    selected: Hash | None
    reason: Text
    evaluated: int
    failed: int
    infeasible: int
    feasible: tuple[Hash, ...]
    front: tuple[Hash, ...]
    mean_ranks: tuple[tuple[Hash, Decimal], ...]


def objective_vector(spec: ObjectiveSpec, record: TrialRecord) -> list[Decimal]:
    assert record.outcome is not None
    metrics = record.outcome.as_dict()
    # Minimized objectives are negated so that larger is always better.
    return [
        metrics[o.metric] if o.direction == "maximize" else -metrics[o.metric]
        for o in spec.objectives
    ]


def dominates(a: Sequence[Decimal], b: Sequence[Decimal]) -> bool:
    return all(x >= y for x, y in zip(a, b, strict=True)) and any(
        x > y for x, y in zip(a, b, strict=True)
    )


def _ranks(column: list[Decimal]) -> list[Decimal]:
    """Rank 1 is the largest; ties share the average rank."""

    order = sorted(range(len(column)), key=lambda i: -column[i])
    ranks = [Decimal(0)] * len(column)
    i = 0
    while i < len(order):
        j = i
        while j + 1 < len(order) and column[order[j + 1]] == column[order[i]]:
            j += 1
        shared = Decimal(i + j + 2) / 2
        for k in range(i, j + 1):
            ranks[order[k]] = shared
        i = j + 1
    return ranks


def select(spec: ObjectiveSpec, records: Sequence[TrialRecord]) -> Selection:
    """The selection implied by ``records`` (duplicates by identity count once)."""

    unique = {r.identity: r for r in records}
    ok = [r for r in unique.values() if r.status == "ok"]
    failed = len(unique) - len(ok)
    feasible = [r for r in ok if r.outcome and spec.feasible(r.outcome.as_dict())]
    infeasible = len(ok) - len(feasible)
    if not feasible:
        return Selection(
            selected=None,
            reason="no candidate passes the gates and the sample rule",
            evaluated=len(ok),
            failed=failed,
            infeasible=infeasible,
            feasible=(),
            front=(),
            mean_ranks=(),
        )
    vectors = [objective_vector(spec, r) for r in feasible]
    front_idx = [
        i
        for i, v in enumerate(vectors)
        if not any(dominates(w, v) for j, w in enumerate(vectors) if j != i)
    ]
    columns = [[v[c] for v in vectors] for c in range(len(spec.objectives))]
    per_column = [_ranks(col) for col in columns]
    with localcontext(CONTEXT):
        mean_rank = [
            sum((col[i] for col in per_column), Decimal(0)) / len(per_column)
            for i in range(len(feasible))
        ]
    best = min(front_idx, key=lambda i: (mean_rank[i], feasible[i].point))
    return Selection(
        selected=feasible[best].identity,
        reason="lowest mean rank on the Pareto front of the feasible candidates",
        evaluated=len(ok),
        failed=failed,
        infeasible=infeasible,
        feasible=tuple(r.identity for r in feasible),
        front=tuple(feasible[i].identity for i in front_idx),
        mean_ranks=tuple((feasible[i].identity, mean_rank[i]) for i in range(len(feasible))),
    )
