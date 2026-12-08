"""Grid and Random Search (F6.1): reproducible, budgeted, isolated per trial.

* **Determinism.** Grid walks the valid points in lexicographic order; Random draws
  ``min(max_trials, valid points)`` distinct points from ``random.Random(seed)``. Each
  trial has an identity (protocol, point, window, scenario) and its own seed derived from
  it, so reordering or caching does not change a trial's inputs.
* **Isolation.** An evaluator gets a context (a copy of the point, the window it may read)
  and no shared state. An exception becomes a failed record (class and a short message,
  never a traceback or an external body); it does not stop the search until
  ``max_failures``. A window past the development end raises ``HoldoutViolation`` and
  aborts: that is a defect, not a failed trial.
* **Cache.** Results are cached by identity (in memory or in a ``TrialLog`` file), so a
  repeated or resumed search does not recompute. Failed trials are cached too unless
  ``retry_failed``.
* **Budget.** ``max_trials`` counts points considered (cache hits included, so methods
  compare at one budget); ``max_seconds`` bounds evaluation wall time and makes the stop
  depend on the machine (recorded as ``budget_seconds``); ``patience`` stops after that many
  consecutive trials that add nothing to the feasible Pareto front.
* **Resources.** Wall and CPU time per evaluation; peak Python memory when
  ``measure_memory`` (tracemalloc, which slows the evaluator).

Bayesian optimization is deliberately absent: see ADR 0011.
"""

import hashlib
import time
import tracemalloc
from collections.abc import Callable, Sequence
from decimal import Decimal
from typing import Literal

from pydantic import BaseModel, ConfigDict

from quantcore.optimization.contracts import (
    BASE,
    EvaluationContext,
    HoldoutViolation,
    Scenario,
    SearchProtocol,
    StopReason,
    TrialOutcome,
    TrialRecord,
    trial_identity,
)
from quantcore.optimization.log import TrialLog
from quantcore.optimization.selection import Selection, dominates, objective_vector, select
from quantcore.optimization.space import Point
from quantcore.risk.contracts import Hash

type Evaluator = Callable[[EvaluationContext], TrialOutcome]
type Method = Literal["grid", "random"]
_Frozen = ConfigDict(frozen=True, extra="forbid", strict=True)


class SearchResult(BaseModel):
    model_config = _Frozen

    experiment_id: Hash
    method: Method
    records: tuple[TrialRecord, ...]
    cache_hits: int
    evaluations: int
    failures: int
    stop_reason: StopReason
    complete: bool
    valid_points: int
    evaluation_seconds: float
    wall_seconds: float
    selection: Selection
    determinism_hash: Hash

    def record(self, identity: str) -> TrialRecord:
        for item in self.records:
            if item.identity == identity:
                return item
        raise KeyError(identity)


def _digest(
    experiment_id: str, method: str, records: Sequence[TrialRecord], selection: Selection
) -> str:
    parts = [experiment_id, method, *(r.decision_digest() for r in records)]
    parts.append(selection.model_dump_json())
    return hashlib.sha256("\n".join(parts).encode()).hexdigest()


def _trial_seed(identity: str) -> int:
    return int(identity[:15], 16)


def _failure(exc: Exception) -> str:
    message = " ".join(str(exc).split())[:120]
    return f"{type(exc).__name__}: {message}" if message else type(exc).__name__


def evaluate_trial(
    protocol: SearchProtocol,
    evaluator: Evaluator,
    point: Point,
    *,
    window: tuple[str, str] | None = None,
    scenario: Scenario = BASE,
    measure_memory: bool = False,
    clock: Callable[[], float] = time.perf_counter,
    cpu_clock: Callable[[], float] = time.process_time,
) -> TrialRecord:
    """Run one trial inside the development window and seal its record."""

    start, end = protocol.window_start, protocol.development_end
    identity = trial_identity(
        protocol,
        point,
        window_start=start.isoformat(),
        window_end=end.isoformat(),
        scenario=scenario,
    )
    context = EvaluationContext(
        identity=identity,
        point=tuple(point),
        window_start=start,
        window_end=end,
        seed=_trial_seed(identity),
        scenario=scenario,
    )
    tracing_here = measure_memory and not tracemalloc.is_tracing()
    if tracing_here:
        tracemalloc.start()
    elif measure_memory:
        tracemalloc.reset_peak()
    began, cpu = clock(), cpu_clock()
    outcome: TrialOutcome | None = None
    failure: str | None = None
    try:
        outcome = evaluator(context)
    except HoldoutViolation:
        raise
    except Exception as exc:
        failure = _failure(exc)
    elapsed, cpu_used = clock() - began, cpu_clock() - cpu
    peak: int | None = None
    if measure_memory:
        peak = tracemalloc.get_traced_memory()[1]
        if tracing_here:
            tracemalloc.stop()
    if outcome is not None:
        if outcome.window_end > protocol.development_end or outcome.window_start < start:
            raise HoldoutViolation(
                f"trial read {outcome.window_start.isoformat()}..{outcome.window_end.isoformat()}"
                f" outside the development window"
            )
        missing = protocol.objectives.metric_names - set(dict(outcome.metrics))
        if outcome.scenario != scenario.name:
            failure, outcome = "scenario_mismatch", None
        elif missing:
            failure, outcome = f"missing_metrics: {','.join(sorted(missing))}", None
    record = TrialRecord(
        identity=identity,
        experiment_id=protocol.fingerprint(),
        point=tuple(point),
        status="ok" if outcome is not None else "failed",
        outcome=outcome,
        failure=failure if outcome is None else None,
        elapsed_seconds=max(0.0, elapsed),
        cpu_seconds=max(0.0, cpu_used),
        peak_memory_bytes=peak,
    )
    return record.sealed()


def run_search(
    protocol: SearchProtocol,
    method: Method,
    evaluator: Evaluator,
    *,
    log: TrialLog | None = None,
    retry_failed: bool = False,
    measure_memory: bool = False,
    clock: Callable[[], float] = time.perf_counter,
    cpu_clock: Callable[[], float] = time.process_time,
) -> SearchResult:
    """Search the space within the budget and select inside the development window."""

    cache = log if log is not None else TrialLog()
    space, budget = protocol.space, protocol.budget
    valid = sum(1 for _ in space.grid()) if space.total_points() <= 200_000 else -1
    if method == "grid":
        every = list(space.grid())
        points = every[: budget.max_trials]
        complete = len(points) == len(every)
    else:
        points = list(space.sample(budget.max_trials, protocol.seed))
        complete = valid >= 0 and len(points) == valid
    records: list[TrialRecord] = []
    front: list[list[Decimal]] = []
    hits = evaluations = failures = stale = 0
    spent = 0.0
    stop: StopReason = "space_exhausted" if complete else "budget_trials"
    began = clock()
    for point in points:
        identity = trial_identity(
            protocol,
            point,
            window_start=protocol.window_start.isoformat(),
            window_end=protocol.development_end.isoformat(),
        )
        cached = cache.get(identity)
        usable = cached is not None and (
            cached.outcome is None
            or protocol.objectives.metric_names <= set(dict(cached.outcome.metrics))
        )
        if cached is not None and usable and (cached.status == "ok" or not retry_failed):
            record, hits = cached, hits + 1
        else:
            if budget.max_seconds is not None and spent >= budget.max_seconds:
                stop = "budget_seconds"
                break
            record = evaluate_trial(
                protocol,
                evaluator,
                point,
                measure_memory=measure_memory,
                clock=clock,
                cpu_clock=cpu_clock,
            )
            cache.put(record)
            evaluations += 1
            spent += record.elapsed_seconds
        records.append(record)
        if record.status == "failed":
            failures += 1
            if failures >= budget.max_failures:
                stop = "max_failures"
                break
        improved = False
        if record.outcome is not None and protocol.objectives.feasible(record.outcome.as_dict()):
            vector = objective_vector(protocol.objectives, record)
            if not any(dominates(other, vector) or other == vector for other in front):
                front = [o for o in front if not dominates(vector, o)] + [vector]
                improved = True
        stale = 0 if improved else stale + 1
        if budget.patience is not None and stale >= budget.patience:
            stop = "patience"
            break
    selection = select(protocol.objectives, records)
    return SearchResult(
        experiment_id=protocol.fingerprint(),
        method=method,
        records=tuple(records),
        cache_hits=hits,
        evaluations=evaluations,
        failures=failures,
        stop_reason=stop,
        complete=complete and stop == "space_exhausted",
        valid_points=valid,
        evaluation_seconds=spent,
        wall_seconds=max(0.0, clock() - began),
        selection=selection,
        determinism_hash=_digest(protocol.fingerprint(), method, records, selection),
    )
