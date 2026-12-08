"""Synthetic controlled cases for the 06.1 search and selection (contract tests, not evidence)."""

from datetime import UTC, datetime, timedelta
from decimal import Decimal as D
from pathlib import Path

import pytest
from pydantic import ValidationError

from quantcore.optimization.compare import compare_methods
from quantcore.optimization.contracts import (
    Budget,
    EvaluationContext,
    Gate,
    HoldoutViolation,
    Objective,
    ObjectiveSpec,
    Scenario,
    SearchProtocol,
    TrialOutcome,
    TrialRecord,
)
from quantcore.optimization.log import LogError, TrialLog
from quantcore.optimization.search import evaluate_trial, run_search
from quantcore.optimization.selection import select
from quantcore.optimization.space import (
    ForbiddenCombination,
    OrderConstraint,
    ParameterSpace,
    SpaceError,
    canonical_decimal,
    choices,
    decimal_range,
    int_range,
)

pytestmark = pytest.mark.synthetic

T0 = datetime(2026, 1, 1, tzinfo=UTC)
DEV_END = T0 + timedelta(days=60)
H_START = DEV_END + timedelta(days=1)
H_END = H_START + timedelta(days=30)
HASH = "a" * 64


def objectives(min_sample: int = 5) -> ObjectiveSpec:
    return ObjectiveSpec(
        objectives=(
            Objective(metric="net_return", family="net_return", direction="maximize"),
            Objective(metric="max_drawdown", family="drawdown", direction="minimize"),
            Objective(metric="stability", family="stability", direction="maximize"),
        ),
        gates=(Gate(metric="max_drawdown", op="le", threshold=D("0.3")),),
        sample_metric="closed_trades",
        min_sample=min_sample,
    )


def space() -> ParameterSpace:
    return ParameterSpace(
        parameters=(
            int_range("fast", 2, 6),
            int_range("slow", 4, 12, 2),
            choices("style", "a", "b"),
        ),
        constraints=(OrderConstraint(smaller="fast", larger="slow"),),
    )


def protocol(max_trials: int = 100, **kw: object) -> SearchProtocol:
    base: dict[str, object] = {
        "name": "t",
        "evaluator_id": "synthetic@1",
        "dataset_manifest_hash": HASH,
        "dataset_mode": "reconstructed",
        "space": space(),
        "objectives": objectives(),
        "budget": Budget(max_trials=max_trials),
        "window_start": T0,
        "development_end": DEV_END,
        "embargo": timedelta(hours=6),
        "holdout_start": H_START,
        "holdout_end": H_END,
        "seed": 7,
    }
    base.update(kw)
    return SearchProtocol.model_validate(base)


def outcome(ctx: EvaluationContext, **over: D) -> TrialOutcome:
    p = dict(ctx.point)
    fast, slow = D(p["fast"]), D(p["slow"])
    values = {
        "net_return": (fast - D(4)) * D("0.01") - (slow - D(8)).copy_abs() * D("0.002"),
        "max_drawdown": D("0.05") + fast * D("0.01"),
        "stability": D("0.5") + (slow - fast) * D("0.02"),
        "closed_trades": D(30),
    }
    values.update(over)
    return TrialOutcome(
        metrics=tuple(values.items()),
        window_start=ctx.window_start,
        window_end=ctx.window_end,
        scenario=ctx.scenario.name,
    )


# ---- space ---------------------------------------------------------------------------


def test_space_grid_is_ordered_and_constrained() -> None:
    points = list(space().grid())
    assert points[0] == (("fast", "2"), ("slow", "4"), ("style", "a"))
    assert points[1] == (("fast", "2"), ("slow", "4"), ("style", "b"))
    assert all(int(dict(p)["fast"]) < int(dict(p)["slow"]) for p in points)
    assert len(points) == 42  # 5*5*2 = 50 before the order constraint


def test_space_rejects_unsorted_non_canonical_and_bad_constraints() -> None:
    with pytest.raises(ValidationError):
        ParameterSpace(parameters=(int_range("b", 1, 2), int_range("a", 1, 2)))
    with pytest.raises(ValueError):
        decimal_range("x", D("0"), D("1"), D("0"))
    with pytest.raises(ValidationError):
        ParameterSpace(
            parameters=(int_range("a", 1, 2),),
            constraints=(OrderConstraint(smaller="a", larger="z"),),
        )
    with pytest.raises(ValidationError):
        ParameterSpace(
            parameters=(choices("c", "x", "y"), int_range("a", 1, 2)),
            constraints=(OrderConstraint(smaller="a", larger="c"),),
        )
    with pytest.raises(ValidationError):
        ParameterSpace(
            parameters=(choices("c", "x"),),
            constraints=(ForbiddenCombination(assignments=(("c", "nope"),)),),
        )
    assert canonical_decimal(D("1.50")) == "1.5" and canonical_decimal(D("-0.0")) == "0"
    assert decimal_range("x", D("0.1"), D("0.3"), D("0.1")).values == ("0.1", "0.2", "0.3")


def test_space_validates_points_and_forbidden() -> None:
    s = ParameterSpace(
        parameters=(int_range("a", 1, 3), choices("c", "x", "y")),
        constraints=(ForbiddenCombination(assignments=(("a", "2"), ("c", "x"))),),
    )
    assert s.is_valid({"a": "1", "c": "x"})
    assert not s.is_valid({"a": "2", "c": "x"})
    assert not s.is_valid({"a": "9", "c": "x"})
    with pytest.raises(SpaceError):
        s.validate_point({"a": "1"})
    assert len(list(s.grid())) == 5


def test_sample_is_seeded_distinct_and_valid() -> None:
    s = space()
    a, b = s.sample(10, 3), s.sample(10, 3)
    assert a == b and len(set(a)) == 10 and a != s.sample(10, 4)
    assert all(s.is_valid(dict(p)) for p in a)
    everything = s.sample(1000, 1)
    assert sorted(everything) == sorted(s.grid()) and len(everything) == 42


def test_sample_of_a_huge_space_rejects_and_gives_up() -> None:
    big = ParameterSpace(
        parameters=(int_range("a", 1, 1000), int_range("b", 1, 1000)),
        constraints=(OrderConstraint(smaller="a", larger="b"),),
    )
    pts = big.sample(20, 5)
    assert len(set(pts)) == 20 and all(big.is_valid(dict(p)) for p in pts)
    tight = ParameterSpace(
        parameters=(int_range("a", 1, 1000), int_range("b", 1, 1000)),
        constraints=(
            OrderConstraint(smaller="b", larger="a"),
            OrderConstraint(smaller="a", larger="b"),
        ),
    )
    with pytest.raises(SpaceError):
        tight.sample(5, 1)


# ---- contracts -----------------------------------------------------------------------


def test_objectives_refuse_a_single_metric_selection() -> None:
    ret = Objective(metric="net_return", family="net_return", direction="maximize")
    with pytest.raises(ValidationError):
        ObjectiveSpec(objectives=(ret,), sample_metric="n", min_sample=5)
    with pytest.raises(ValidationError):  # three metrics but only two families
        ObjectiveSpec(
            objectives=(
                ret,
                Objective(metric="sharpe", family="net_return", direction="maximize"),
                Objective(metric="dd", family="drawdown", direction="minimize"),
            ),
            sample_metric="n",
            min_sample=5,
        )
    with pytest.raises(ValidationError):  # return + risk + drawdown: no stability or cost
        ObjectiveSpec(
            objectives=(
                ret,
                Objective(metric="vol", family="risk", direction="minimize"),
                Objective(metric="dd", family="drawdown", direction="minimize"),
            ),
            sample_metric="n",
            min_sample=5,
        )
    with pytest.raises(ValidationError):  # wrong direction for a drawdown
        Objective.model_validate({"metric": "dd", "family": "drawdown", "direction": "maximize"})
        ObjectiveSpec(
            objectives=(
                ret,
                Objective(metric="dd", family="drawdown", direction="maximize"),
                Objective(metric="st", family="stability", direction="maximize"),
            ),
            sample_metric="n",
            min_sample=5,
        )


def test_protocol_windows_and_fingerprint() -> None:
    p = protocol()
    assert p.fingerprint() == protocol().fingerprint()
    assert p.fingerprint() != protocol(seed=8).fingerprint()
    assert p.evaluation_fingerprint() == protocol(seed=8).evaluation_fingerprint()
    assert (
        p.evaluation_fingerprint() == protocol(budget=Budget(max_trials=3)).evaluation_fingerprint()
    )
    with pytest.raises(ValidationError):  # holdout inside the embargo
        protocol(holdout_start=DEV_END + timedelta(hours=1))
    with pytest.raises(ValidationError):
        protocol(development_end=T0)


# ---- search --------------------------------------------------------------------------


def test_grid_and_random_are_deterministic_and_idempotent() -> None:
    p = protocol()
    a = run_search(p, "grid", outcome)
    b = run_search(p, "grid", outcome)
    assert a.determinism_hash == b.determinism_hash and a.complete
    assert a.selection.selected is not None
    r1 = run_search(protocol(10), "random", outcome)
    r2 = run_search(protocol(10), "random", outcome)
    assert r1.determinism_hash == r2.determinism_hash and not r1.complete
    assert len(r1.records) == 10 and r1.stop_reason == "budget_trials"
    assert (
        run_search(protocol(10, seed=9), "random", outcome).determinism_hash != r1.determinism_hash
    )


def test_budget_is_respected_and_grid_truncation_is_flagged() -> None:
    result = run_search(protocol(5), "grid", outcome)
    assert len(result.records) == 5 and not result.complete
    assert result.stop_reason == "budget_trials"


def test_cache_by_identity_across_methods_and_budgets() -> None:
    log = TrialLog()
    first = run_search(protocol(10), "random", outcome, log=log)
    assert first.evaluations == 10 and first.cache_hits == 0
    again = run_search(protocol(10), "random", outcome, log=log)
    assert again.evaluations == 0 and again.cache_hits == 10
    assert again.determinism_hash == first.determinism_hash
    grid = run_search(protocol(100, seed=1), "grid", outcome, log=log)
    assert grid.cache_hits >= 1 and grid.evaluations + grid.cache_hits == len(grid.records)


def test_persistence_resume_and_tamper_detection(tmp_path: Path) -> None:
    path = tmp_path / "trials.jsonl"
    first = run_search(protocol(8), "random", outcome, log=TrialLog(path))
    reopened = TrialLog(path)
    assert len(reopened) == 8
    resumed = run_search(protocol(8), "random", outcome, log=reopened)
    assert resumed.evaluations == 0 and resumed.determinism_hash == first.determinism_hash
    text = path.read_text(encoding="utf-8")
    path.write_text(text.replace('"net_return"', '"net_returN"', 1), encoding="utf-8")
    with pytest.raises(LogError):
        TrialLog(path)
    path.write_text("not json\n", encoding="utf-8")
    with pytest.raises(LogError):
        TrialLog(path)


def test_failures_are_isolated_recorded_and_cached() -> None:
    calls: list[str] = []

    def flaky(ctx: EvaluationContext) -> TrialOutcome:
        calls.append(ctx.identity)
        if dict(ctx.point)["style"] == "b":
            raise RuntimeError("boom\nwith  detail " + "x" * 500)
        return outcome(ctx)

    log = TrialLog()
    wide = Budget(max_trials=100, max_failures=100)
    result = run_search(protocol(budget=wide), "grid", flaky, log=log)
    assert result.failures == 21 and result.selection.failed == 21
    failed = [r for r in result.records if r.status == "failed"]
    assert all(r.failure and r.failure.startswith("RuntimeError: boom with detail") for r in failed)
    assert all(len(r.failure or "") < 150 for r in failed)
    assert result.selection.selected is not None
    n = len(calls)
    run_search(protocol(budget=wide), "grid", flaky, log=log)
    assert len(calls) == n  # failures are cached
    run_search(protocol(budget=wide), "grid", flaky, log=log, retry_failed=True)
    assert len(calls) == n + 21


def test_max_failures_stops_the_search() -> None:
    def broken(ctx: EvaluationContext) -> TrialOutcome:
        raise ValueError("no")

    p = protocol(budget=Budget(max_trials=100, max_failures=3))
    result = run_search(p, "grid", broken)
    assert result.stop_reason == "max_failures" and result.failures == 3
    assert result.selection.selected is None and "no candidate" in result.selection.reason


def test_time_budget_uses_the_injected_clock() -> None:
    ticks = iter(range(0, 10_000))

    def clock() -> float:
        return float(next(ticks))

    p = protocol(budget=Budget(max_trials=100, max_seconds=5))
    result = run_search(p, "grid", outcome, clock=clock)
    assert result.stop_reason == "budget_seconds"
    assert 0 < len(result.records) < 42


def test_patience_stops_after_no_improvement() -> None:
    def flat(ctx: EvaluationContext) -> TrialOutcome:
        return outcome(ctx, net_return=D("0.01"), max_drawdown=D("0.1"), stability=D("0.5"))

    p = protocol(budget=Budget(max_trials=100, patience=4))
    result = run_search(p, "grid", flat)
    assert result.stop_reason == "patience" and len(result.records) == 5


def test_holdout_data_is_never_given_nor_accepted() -> None:
    seen: list[datetime] = []

    def spy(ctx: EvaluationContext) -> TrialOutcome:
        seen.append(ctx.window_end)
        return outcome(ctx)

    run_search(protocol(3), "grid", spy)
    assert set(seen) == {DEV_END}

    def greedy(ctx: EvaluationContext) -> TrialOutcome:
        out = outcome(ctx)
        return out.model_copy(update={"window_end": H_END})

    with pytest.raises(HoldoutViolation):
        run_search(protocol(3), "grid", greedy)

    def early(ctx: EvaluationContext) -> TrialOutcome:
        return outcome(ctx).model_copy(update={"window_start": T0 - timedelta(days=1)})

    with pytest.raises(HoldoutViolation):
        run_search(protocol(3), "grid", early)


def test_invalid_outcomes_become_failures() -> None:
    def missing(ctx: EvaluationContext) -> TrialOutcome:
        out = outcome(ctx)
        return out.model_copy(update={"metrics": out.metrics[:1]})

    r = run_search(protocol(2), "grid", missing)
    assert all((x.failure or "").startswith("missing_metrics") for x in r.records)

    def wrong_scenario(ctx: EvaluationContext) -> TrialOutcome:
        return outcome(ctx).model_copy(update={"scenario": "other"})

    r2 = run_search(protocol(2), "grid", wrong_scenario)
    assert all(x.failure == "scenario_mismatch" for x in r2.records)
    with pytest.raises(ValidationError):  # floats and booleans are not metric values
        TrialOutcome(
            metrics=(("a", 0.5),),  # type: ignore[arg-type]
            window_start=T0,
            window_end=DEV_END,
        )


def test_evaluate_trial_records_resources_and_scenario() -> None:
    pr = protocol()
    rec = evaluate_trial(
        pr,
        outcome,
        (("fast", "2"), ("slow", "4"), ("style", "a")),
        scenario=Scenario(name="costly", cost_multiplier=D(2)),
        measure_memory=True,
    )
    assert rec.status == "ok" and rec.peak_memory_bytes is not None
    assert rec.elapsed_seconds >= 0 and rec.cpu_seconds >= 0
    assert rec.record_hash == rec.compute_hash()
    base = evaluate_trial(pr, outcome, (("fast", "2"), ("slow", "4"), ("style", "a")))
    assert base.identity != rec.identity and base.decision_digest() != rec.decision_digest()
    with pytest.raises(ValidationError):
        Scenario(name="bad", cost_multiplier=D("0.5"))


# ---- selection -----------------------------------------------------------------------


def _record(i: int, **metrics: D) -> TrialRecord:
    base = {
        "net_return": D("0.1"),
        "max_drawdown": D("0.1"),
        "stability": D("0.6"),
        "closed_trades": D(20),
    }
    base.update(metrics)
    return TrialRecord(
        identity=f"{i:064x}",
        experiment_id=HASH,
        point=(("p", str(i)),),
        status="ok",
        outcome=TrialOutcome(metrics=tuple(base.items()), window_start=T0, window_end=DEV_END),
    ).sealed()


def test_selection_gates_front_and_mean_rank() -> None:
    spec = objectives()
    records = [
        _record(1, net_return=D("0.9"), max_drawdown=D("0.5")),  # best return, breaks the gate
        _record(2, net_return=D("0.2")),
        _record(3, net_return=D("0.3"), max_drawdown=D("0.25"), stability=D("0.4")),
        _record(4, net_return=D("0.1"), closed_trades=D(2)),  # too few trades
        _record(5, net_return=D("0.15"), max_drawdown=D("0.2")),  # dominated by 2
    ]
    sel = select(spec, records)
    assert sel.selected == f"{2:064x}" and sel.infeasible == 2
    assert f"{5:064x}" not in sel.front and f"{3:064x}" in sel.front
    assert select(spec, records).model_dump_json() == sel.model_dump_json()


def test_selection_is_empty_when_nothing_is_feasible() -> None:
    sel = select(objectives(), [_record(1, closed_trades=D(1))])
    assert sel.selected is None and sel.infeasible == 1


def test_selection_ties_break_by_point() -> None:
    sel = select(objectives(), [_record(7), _record(3)])
    assert sel.selected == f"{3:064x}"


def test_no_single_metric_wins_selection() -> None:
    """The best return alone does not win when it ranks last on the other objectives."""

    records = [
        _record(1, net_return=D("0.5"), max_drawdown=D("0.29"), stability=D("0.1")),
        _record(2, net_return=D("0.3"), max_drawdown=D("0.05"), stability=D("0.9")),
        _record(3, net_return=D("0.31"), max_drawdown=D("0.06"), stability=D("0.85")),
    ]
    chosen = select(objectives(), records).selected
    assert chosen == f"{2:064x}" and chosen != f"{1:064x}"


# ---- comparison ----------------------------------------------------------------------


def test_compare_methods_reports_cost_and_repeatability() -> None:
    p = protocol(12)
    cmp = compare_methods(p, outcome, seeds=[1, 2, 3, 4])
    assert cmp.grid.points_considered == 12 and not cmp.grid.complete
    assert all(r.evaluations == 12 for r in cmp.random)
    assert cmp.modal_share is not None and cmp.random_found_grid_choice is None
    assert any("not a reference" in c for c in cmp.caveats)
    full = compare_methods(protocol(100), outcome, seeds=[1, 2])
    assert full.grid.complete and full.random_found_grid_choice == 2
    assert full.modal_share == D(1)
    with pytest.raises(ValueError):
        compare_methods(p, outcome, seeds=[1])
