"""Method comparison at one budget and one dataset (F6.1): cost and repeatability.

Grid runs once; Random runs once per seed. Each method uses its own fresh cache, so the
evaluation counts and times are what that method really costs (no trial is paid by another
method). Repeatability is the share of Random seeds that select the most frequent point and
the spread of the selected metrics. Grid is a reference only when it covered the whole
space within the budget.
"""

from collections import Counter
from collections.abc import Sequence
from decimal import Decimal

from pydantic import BaseModel, ConfigDict

from quantcore.optimization.contracts import SearchProtocol
from quantcore.optimization.search import Evaluator, Method, SearchResult, run_search
from quantcore.optimization.space import Point
from quantcore.risk.contracts import Hash, Text

_Frozen = ConfigDict(frozen=True, extra="forbid", strict=True)


class MethodSummary(BaseModel):
    model_config = _Frozen

    method: Method
    seed: int | None
    points_considered: int
    evaluations: int
    failures: int
    feasible: int
    evaluation_seconds: float
    selected_point: Point | None
    selected_metrics: tuple[tuple[Text, Decimal], ...]
    stop_reason: Text
    complete: bool
    determinism_hash: Hash


class MethodComparison(BaseModel):
    model_config = _Frozen

    budget_trials: int
    grid: MethodSummary
    random: tuple[MethodSummary, ...]
    modal_share: Decimal | None
    distinct_selected: int
    random_found_grid_choice: int | None
    caveats: tuple[Text, ...]


def summarize(result: SearchResult, seed: int | None) -> MethodSummary:
    chosen = result.selection.selected
    point: Point | None = None
    metrics: tuple[tuple[str, Decimal], ...] = ()
    if chosen is not None:
        record = result.record(chosen)
        point = record.point
        assert record.outcome is not None
        metrics = record.outcome.metrics
    return MethodSummary(
        method=result.method,
        seed=seed,
        points_considered=len(result.records),
        evaluations=result.evaluations,
        failures=result.failures,
        feasible=len(result.selection.feasible),
        evaluation_seconds=result.evaluation_seconds,
        selected_point=point,
        selected_metrics=metrics,
        stop_reason=result.stop_reason,
        complete=result.complete,
        determinism_hash=result.determinism_hash,
    )


def compare_methods(
    protocol: SearchProtocol, evaluator: Evaluator, seeds: Sequence[int]
) -> MethodComparison:
    """Grid versus Random (one run per seed) on the same protocol, data and budget."""

    if len(seeds) < 2 or len(set(seeds)) != len(seeds):
        raise ValueError("repeatability needs at least two distinct seeds")
    grid = summarize(run_search(protocol, "grid", evaluator), None)
    runs = [
        summarize(run_search(protocol.model_copy(update={"seed": seed}), "random", evaluator), seed)
        for seed in seeds
    ]
    picks = [r.selected_point for r in runs if r.selected_point is not None]
    counts = Counter(picks)
    modal = max(counts.values()) if counts else 0
    caveats = [
        "A comparison of methods says nothing about the strategy: no approval is implied.",
        "Each method used its own fresh cache; times are those of this machine only.",
    ]
    if not grid.complete:
        caveats.append("Grid did not cover the space within the budget: not a reference.")
    return MethodComparison(
        budget_trials=protocol.budget.max_trials,
        grid=grid,
        random=tuple(runs),
        modal_share=Decimal(modal) / Decimal(len(runs)) if counts else None,
        distinct_selected=len(counts),
        random_found_grid_choice=(
            sum(1 for p in picks if p == grid.selected_point)
            if grid.complete and grid.selected_point is not None
            else None
        ),
        caveats=tuple(caveats),
    )
