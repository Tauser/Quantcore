"""Synthetic controlled cases for the 06.2 validation flow (contract tests, not evidence)."""

from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from decimal import Decimal as D
from pathlib import Path

import pytest
from pydantic import ValidationError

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
)
from quantcore.optimization.contracts import GroupOutcome as Group
from quantcore.optimization.search import SearchResult, run_search
from quantcore.optimization.space import ParameterSpace, int_range
from quantcore.validation.decision import ValidationVerdict, decide
from quantcore.validation.protocol import (
    ApprovalCriteria,
    FrozenValidation,
    ValidationProtocol,
    freeze_validation,
)
from quantcore.validation.registry import (
    ModelInputs,
    ModelRegistry,
    ModelVersion,
    RegistryError,
)
from quantcore.validation.robustness import sensitivity
from quantcore.validation.splits import (
    Fold,
    Segment,
    SplitError,
    chronological_split,
    verify_folds,
    walk_forward_folds,
)
from quantcore.validation.walk_forward import (
    FrozenSelection,
    HoldoutAlreadyConsumed,
    HoldoutError,
    HoldoutLedger,
    SelectionError,
    WalkForwardResult,
    evaluate_holdout,
    freeze_selection,
    run_walk_forward,
)

pytestmark = pytest.mark.synthetic

T0 = datetime(2026, 1, 1, tzinfo=UTC)
DEV_END = T0 + timedelta(days=630)
H_START = DEV_END + timedelta(days=2)
H_END = H_START + timedelta(days=40)
FREEZE = T0 - timedelta(days=1)
HASH = "a" * 64
COST_HIT = D("0.0004")


def rate_good(p: dict[str, str]) -> D:
    return (
        D("0.002")
        - D("0.0003") * abs(int(p["fast"]) - 3)
        - D("0.0001") * abs(int(p["slow"]) - 8) / 2
    )


def evaluator_with(rate_fn=rate_good, cost_hit: D = COST_HIT):  # type: ignore[no-untyped-def]
    def evaluate(ctx: EvaluationContext) -> TrialOutcome:
        days = D(str((ctx.window_end - ctx.window_start).total_seconds())) / D(86400)
        wobble = (D(int(ctx.identity[:6], 16) % 2001) - D(1000)) / D(1000) * D("0.03")
        net = rate_fn(dict(ctx.point)) * days * (1 + wobble)
        net -= (ctx.scenario.cost_multiplier - 1) * cost_hit * days
        half = days / 2
        return TrialOutcome(
            metrics=(
                ("net_return", net),
                ("max_drawdown", D("0.08")),
                ("stability", D("0.7")),
                ("closed_trades", days.to_integral_value()),
            ),
            window_start=ctx.window_start,
            window_end=ctx.window_end,
            scenario=ctx.scenario.name,
            groups=(
                Group(
                    dimension="regime", group="calm", net_return=net * D("0.6"), trades=int(half)
                ),
                Group(
                    dimension="regime", group="wild", net_return=net * D("0.4"), trades=int(half)
                ),
            ),
        )

    return evaluate


def objectives() -> ObjectiveSpec:
    return ObjectiveSpec(
        objectives=(
            Objective(metric="net_return", family="net_return", direction="maximize"),
            Objective(metric="max_drawdown", family="drawdown", direction="minimize"),
            Objective(metric="stability", family="stability", direction="maximize"),
        ),
        gates=(Gate(metric="max_drawdown", op="le", threshold=D("0.3")),),
        sample_metric="closed_trades",
        min_sample=5,
    )


def search(mode: str = "observed", **kw: object) -> SearchProtocol:
    base: dict[str, object] = {
        "name": "wf",
        "evaluator_id": "synthetic@1",
        "dataset_manifest_hash": HASH,
        "dataset_mode": mode,
        "space": ParameterSpace(parameters=(int_range("fast", 2, 4), int_range("slow", 6, 10, 2))),
        "objectives": objectives(),
        "budget": Budget(max_trials=50),
        "window_start": T0,
        "development_end": DEV_END,
        "embargo": timedelta(days=1),
        "holdout_start": H_START,
        "holdout_end": H_END,
        "seed": 3,
    }
    base.update(kw)
    return SearchProtocol.model_validate(base)


def vprotocol(mode: str = "observed", criteria: ApprovalCriteria | None = None, **kw: object):  # type: ignore[no-untyped-def]
    base: dict[str, object] = {
        "name": "val",
        "search": search(mode),
        "method": "grid",
        "mode": "rolling",
        "train_length": timedelta(days=120),
        "validation_length": timedelta(days=30),
        "step": timedelta(days=30),
        "label_horizon": timedelta(days=1),
        "universe": ("BTCUSDT",),
        "universe_hash": "b" * 64,
        "benchmarks": ("buy_and_hold", "cash"),
        "stress": (Scenario(name="costly2x", cost_multiplier=D(2)),),
        "family_size": 1,
        "criteria": criteria or ApprovalCriteria(),
        "resamples": 20000,
    }
    base.update(kw)
    return ValidationProtocol.model_validate(base)


@dataclass
class Pipeline:
    frozen: FrozenValidation
    wf: WalkForwardResult
    final: SearchResult
    selection: FrozenSelection
    ledger: HoldoutLedger
    verdict: ValidationVerdict


def pipeline(evaluator=None, mode: str = "observed", reveal: bool = True, **kw: object) -> Pipeline:  # type: ignore[no-untyped-def]
    evaluator = evaluator or evaluator_with()
    frozen = freeze_validation(vprotocol(mode, **kw), FREEZE)  # type: ignore[arg-type]
    wf = run_walk_forward(frozen, evaluator)
    final = run_search(frozen.protocol.search, "grid", evaluator)
    selection = freeze_selection(frozen, final, wf, FREEZE + timedelta(hours=1))
    ledger = HoldoutLedger()
    holdout = (
        evaluate_holdout(frozen, selection, evaluator, ledger, FREEZE + timedelta(hours=2))
        if reveal and selection.point is not None
        else None
    )
    verdict = decide(frozen, wf, final, selection, holdout, ledger)
    return Pipeline(frozen, wf, final, selection, ledger, verdict)


def status_of(v: ValidationVerdict, name: str) -> str:
    return next(c.status for c in v.checks if c.name == name)


# ---- splits --------------------------------------------------------------------------


def test_chronological_split_is_ordered_purged_and_covers_the_window() -> None:
    train, val, test = chronological_split(
        T0,
        T0 + timedelta(days=100),
        train_share=D("0.6"),
        validation_share=D("0.2"),
        label_horizon=timedelta(days=2),
        embargo=timedelta(days=1),
    )
    assert train.end + timedelta(days=3) == val.start
    assert val.end + timedelta(days=3) == test.start
    assert train.start == T0 and test.end == T0 + timedelta(days=100)
    with pytest.raises(SplitError):
        chronological_split(
            T0,
            T0 + timedelta(days=10),
            train_share=D("0.6"),
            validation_share=D("0.3"),
            label_horizon=timedelta(days=5),
            embargo=timedelta(0),
        )
    with pytest.raises(SplitError):
        chronological_split(
            T0,
            T0 + timedelta(days=10),
            train_share=D("0.6"),
            validation_share=D("0.5"),
            label_horizon=timedelta(0),
            embargo=timedelta(0),
        )


def test_walk_forward_rolling_and_expanding_layouts() -> None:
    args = {
        "train_length": timedelta(days=120),
        "validation_length": timedelta(days=30),
        "step": timedelta(days=30),
        "label_horizon": timedelta(days=1),
        "embargo": timedelta(days=1),
    }
    rolling = walk_forward_folds(T0, DEV_END, mode="rolling", **args)
    expanding = walk_forward_folds(T0, DEV_END, mode="expanding", **args)
    assert len(rolling) == len(expanding) == 16
    assert all(f.train.length == timedelta(days=120) for f in rolling)
    assert all(f.train.start == T0 for f in expanding)
    assert expanding[-1].train.length == timedelta(days=570)
    for fold in rolling:
        assert fold.validation.start - fold.train.end == timedelta(days=2)
    assert all(
        a.validation.end <= b.validation.start for a, b in zip(rolling, rolling[1:], strict=False)
    )


def test_walk_forward_refuses_impossible_or_leaky_layouts() -> None:
    kw = {"label_horizon": timedelta(0), "embargo": timedelta(0)}
    with pytest.raises(SplitError):  # overlapping validation windows
        walk_forward_folds(
            T0,
            DEV_END,
            mode="rolling",
            train_length=timedelta(days=60),
            validation_length=timedelta(days=30),
            step=timedelta(days=10),
            **kw,
        )
    with pytest.raises(SplitError):  # window too short
        walk_forward_folds(
            T0,
            T0 + timedelta(days=50),
            mode="rolling",
            train_length=timedelta(days=60),
            validation_length=timedelta(days=30),
            step=timedelta(days=30),
            **kw,
        )


def test_verify_folds_catches_purge_overlap_and_window_violations() -> None:
    def seg(role: str, a: int, b: int) -> Segment:
        return Segment(role=role, start=T0 + timedelta(days=a), end=T0 + timedelta(days=b))  # type: ignore[arg-type]

    def fold(i: int, t: tuple[int, int], v: tuple[int, int]) -> Fold:
        return Fold(
            index=i,
            train=seg("train", *t),
            validation=seg("validation", *v),
            gap=timedelta(days=2),
        )

    end = T0 + timedelta(days=30)
    zero = timedelta(0)
    first, second = fold(0, (0, 10), (12, 20)), fold(1, (8, 18), (20, 28))
    verify_folds(
        (first, second), T0, end, label_horizon=timedelta(days=1), embargo=timedelta(days=1)
    )
    with pytest.raises(SplitError):  # the label horizon would reach into the validation window
        verify_folds((first,), T0, end, label_horizon=timedelta(days=5), embargo=zero)
    with pytest.raises(SplitError):  # validation windows overlap
        verify_folds((first, fold(1, (8, 18), (19, 28))), T0, end, label_horizon=zero, embargo=zero)
    with pytest.raises(SplitError):  # leaves the window
        verify_folds((first,), T0, T0 + timedelta(days=15), label_horizon=zero, embargo=zero)


# ---- protocol ------------------------------------------------------------------------


def test_protocol_freeze_hash_and_tamper_detection() -> None:
    frozen = freeze_validation(vprotocol(), FREEZE)
    assert frozen.protocol_hash == vprotocol().fingerprint()
    other = vprotocol(criteria=ApprovalCriteria(min_oos_net_return=D("-1")))
    assert other.fingerprint() != frozen.protocol_hash
    with pytest.raises(ValidationError):
        FrozenValidation(protocol=other, frozen_at=FREEZE, protocol_hash=frozen.protocol_hash)
    with pytest.raises(ValidationError):  # no stress at twice the costs
        vprotocol(stress=(Scenario(name="mild", cost_multiplier=D("1.2")),))
    with pytest.raises(ValidationError):  # base cannot be redefined
        vprotocol(stress=(Scenario(name="base", cost_multiplier=D(3)),))
    with pytest.raises(ValidationError):
        vprotocol(step=timedelta(days=10))


# ---- walk-forward --------------------------------------------------------------------


def test_walk_forward_searches_train_only_and_evaluates_validation_after_the_gap() -> None:
    seen: list[tuple[datetime, datetime, str]] = []
    inner = evaluator_with()

    def spy(ctx: EvaluationContext) -> TrialOutcome:
        seen.append((ctx.window_start, ctx.window_end, ctx.scenario.name))
        return inner(ctx)

    frozen = freeze_validation(vprotocol(), FREEZE)
    wf = run_walk_forward(frozen, spy)
    assert len(wf.folds) == 16 and wf.result_hash == wf.compute_hash()
    for fold in wf.folds:
        trained = [s for s in seen if (s[0], s[1]) == (fold.fold.train.start, fold.fold.train.end)]
        assert len(trained) == 9
        assert fold.oos is not None and fold.oos.window_start == fold.fold.validation.start
        assert fold.fold.validation.start >= fold.fold.train.end + timedelta(days=2)
        assert len(fold.stress) == 1 and fold.stress[0].scenario == "costly2x"
    assert max(end for _, end, _ in seen) <= DEV_END  # nothing reads the holdout
    again = run_walk_forward(frozen, inner)
    assert again.result_hash == wf.result_hash


def test_a_fold_without_a_feasible_candidate_is_kept_as_such() -> None:
    inner = evaluator_with()

    def sometimes_unusable(ctx: EvaluationContext) -> TrialOutcome:
        out = inner(ctx)
        first_train = ctx.window_end <= T0 + timedelta(days=121)
        if first_train:
            metrics = {k: v for k, v in out.metrics}
            metrics["max_drawdown"] = D("0.9")
            return out.model_copy(update={"metrics": tuple(metrics.items())})
        return out

    wf = run_walk_forward(freeze_validation(vprotocol(), FREEZE), sometimes_unusable)
    assert wf.folds[0].selected_point is None and wf.folds[0].oos is None
    assert all(f.selected_point is not None for f in wf.folds[1:])


def test_a_failing_window_evaluation_does_not_crash_the_flow() -> None:
    inner = evaluator_with()

    def fails_out_of_sample(ctx: EvaluationContext) -> TrialOutcome:
        if ctx.window_end - ctx.window_start == timedelta(days=30):
            raise RuntimeError("no data")
        return inner(ctx)

    wf = run_walk_forward(freeze_validation(vprotocol(), FREEZE), fails_out_of_sample)
    assert all(f.oos is not None and f.oos.status == "failed" for f in wf.folds)


def test_reading_past_the_validation_window_is_a_violation() -> None:
    inner = evaluator_with()

    def greedy(ctx: EvaluationContext) -> TrialOutcome:
        out = inner(ctx)
        if ctx.window_end - ctx.window_start == timedelta(days=30):
            return out.model_copy(update={"window_end": ctx.window_end + timedelta(days=5)})
        return out

    with pytest.raises(HoldoutViolation):
        run_walk_forward(freeze_validation(vprotocol(), FREEZE), greedy)


# ---- holdout and selection -----------------------------------------------------------


def test_selection_freeze_checks_provenance() -> None:
    frozen = freeze_validation(vprotocol(), FREEZE)
    ev = evaluator_with()
    wf = run_walk_forward(frozen, ev)
    final = run_search(frozen.protocol.search, "grid", ev)
    with pytest.raises(SelectionError):  # before the protocol
        freeze_selection(frozen, final, wf, FREEZE - timedelta(days=1))
    sel = freeze_selection(frozen, final, wf, FREEZE)
    assert sel.point is not None and sel.selection_hash
    with pytest.raises(ValidationError):
        FrozenSelection(**{**dict(sel), "point": (("fast", "9"), ("slow", "9"))})
    tampered = wf.model_copy(update={"folds": wf.folds[:-1]})
    with pytest.raises(SelectionError):
        freeze_selection(frozen, final, tampered, FREEZE)


def test_holdout_is_revealed_once_and_every_attempt_is_recorded(tmp_path: Path) -> None:
    ev = evaluator_with()
    frozen = freeze_validation(vprotocol(), FREEZE)
    wf = run_walk_forward(frozen, ev)
    final = run_search(frozen.protocol.search, "grid", ev)
    sel = freeze_selection(frozen, final, wf, FREEZE + timedelta(hours=1))
    path = tmp_path / "ledger.jsonl"
    ledger = HoldoutLedger(path)
    with pytest.raises(HoldoutError):  # before the freeze of the selection
        evaluate_holdout(frozen, sel, ev, ledger, FREEZE)
    result = evaluate_holdout(frozen, sel, ev, ledger, FREEZE + timedelta(hours=2))
    assert result.base.status == "ok" and len(result.stress) == 1
    with pytest.raises(HoldoutAlreadyConsumed):
        evaluate_holdout(frozen, sel, ev, ledger, FREEZE + timedelta(hours=3))
    phases = [e.phase for e in ledger.entries]
    assert phases == ["denied", "opened", "completed", "denied"]
    reloaded = HoldoutLedger(path)
    assert reloaded.consumed(frozen.protocol.holdout_id()) and len(reloaded.entries) == 4
    with pytest.raises(HoldoutAlreadyConsumed):
        evaluate_holdout(frozen, sel, ev, reloaded, FREEZE + timedelta(hours=4))
    text = path.read_text(encoding="utf-8")
    path.write_text(text.replace("reveal started", "reveal startEd", 1), encoding="utf-8")
    with pytest.raises(HoldoutError):
        HoldoutLedger(path)


def test_a_crashed_reveal_still_counts_as_used_and_a_failed_holdout_is_reported() -> None:
    inner = evaluator_with()
    holdout_days = (H_END - H_START).days

    def broken_on_holdout(ctx: EvaluationContext) -> TrialOutcome:
        if (ctx.window_end - ctx.window_start).days == holdout_days:
            raise RuntimeError("source down")
        return inner(ctx)

    p = pipeline(broken_on_holdout)
    assert p.ledger.consumed(p.frozen.protocol.holdout_id())
    assert status_of(p.verdict, "holdout_net_return") == "undefined"
    assert p.verdict.verdict != "approved"


def test_holdout_with_nothing_selected_is_denied() -> None:
    def never_feasible(ctx: EvaluationContext) -> TrialOutcome:
        out = evaluator_with()(ctx)
        metrics = {k: v for k, v in out.metrics}
        metrics["max_drawdown"] = D("0.9")
        return out.model_copy(update={"metrics": tuple(metrics.items())})

    frozen = freeze_validation(vprotocol(), FREEZE)
    wf = run_walk_forward(frozen, never_feasible)
    final = run_search(frozen.protocol.search, "grid", never_feasible)
    sel = freeze_selection(frozen, final, wf, FREEZE)
    assert sel.point is None
    ledger = HoldoutLedger()
    with pytest.raises(HoldoutError):
        evaluate_holdout(frozen, sel, never_feasible, ledger, FREEZE + timedelta(hours=1))
    verdict = decide(frozen, wf, final, sel, None, ledger)
    assert verdict.verdict == "rejected" and status_of(verdict, "selection") == "undefined"
    assert status_of(verdict, "fold_coverage") == "fail"


# ---- decision ------------------------------------------------------------------------


def test_a_consistent_edge_on_observed_data_is_approved_for_paper() -> None:
    v = pipeline().verdict
    assert v.verdict == "approved", [
        (c.name, c.status, c.note) for c in v.checks if c.status != "pass"
    ]
    assert v.verdict_hash == v.compute_hash() and "paper" in v.claim
    assert v.robustness.efficiency is not None and v.robustness.efficiency > D("0.8")
    assert v.robustness.sensitivity.stable_share == D(1)
    assert all("retrospective" not in c for c in v.caveats)


def test_reconstructed_data_never_approves() -> None:
    v = pipeline(mode="reconstructed").verdict
    assert v.verdict == "inconclusive" and status_of(v, "data_mode") == "undefined"
    assert all(c.status == "pass" for c in v.checks if c.name != "data_mode")


def test_no_edge_is_rejected_not_forced() -> None:
    v = pipeline(evaluator_with(rate_fn=lambda p: D("-0.0004"))).verdict
    assert v.verdict == "rejected"
    assert status_of(v, "oos_mean_net_return") == "fail"


def test_an_edge_that_dies_under_costs_is_rejected() -> None:
    thin = evaluator_with(rate_fn=lambda p: D("0.0003"), cost_hit=D("0.0004"))
    v = pipeline(thin).verdict
    assert status_of(v, "stress_oos") == "fail" and v.verdict == "rejected"


def test_an_edge_that_does_not_survive_the_holdout_is_rejected() -> None:
    inner = evaluator_with()
    holdout_days = (H_END - H_START).days

    def decays(ctx: EvaluationContext) -> TrialOutcome:
        out = inner(ctx)
        if (ctx.window_end - ctx.window_start).days == holdout_days:
            metrics = {k: v for k, v in out.metrics}
            metrics["net_return"] = D("-0.05")
            return out.model_copy(update={"metrics": tuple(metrics.items())})
        return out

    v = pipeline(decays).verdict
    assert v.verdict == "rejected" and status_of(v, "holdout_net_return") == "fail"


def test_small_samples_stay_inconclusive() -> None:
    v = pipeline(criteria=ApprovalCriteria(min_oos_trades=100000)).verdict
    assert v.verdict == "inconclusive" and status_of(v, "oos_trades") == "undefined"
    w = pipeline(criteria=ApprovalCriteria(min_folds=17)).verdict
    assert w.verdict == "inconclusive" and status_of(w, "folds_evaluated") == "undefined"


def test_an_unrevealed_holdout_cannot_approve() -> None:
    v = pipeline(reveal=False).verdict
    assert v.verdict == "inconclusive"
    assert status_of(v, "holdout_net_return") == "undefined"
    assert status_of(v, "holdout_single_touch") == "undefined"


def test_complexity_above_the_limit_rejects() -> None:
    v = pipeline(criteria=ApprovalCriteria(max_free_parameters=1)).verdict
    assert status_of(v, "complexity") == "fail" and v.verdict == "rejected"


def test_decide_refuses_mismatched_artifacts() -> None:
    p = pipeline()
    other_frozen = freeze_validation(vprotocol(family_size=2), FREEZE)
    with pytest.raises(ValueError):
        decide(other_frozen, p.wf, p.final, p.selection, None, p.ledger)


def test_retrospective_holdout_is_flagged() -> None:
    frozen = freeze_validation(vprotocol(), H_END + timedelta(days=1))
    ev = evaluator_with()
    wf = run_walk_forward(frozen, ev)
    final = run_search(frozen.protocol.search, "grid", ev)
    sel = freeze_selection(frozen, final, wf, frozen.frozen_at)
    ledger = HoldoutLedger()
    result = evaluate_holdout(frozen, sel, ev, ledger, frozen.frozen_at)
    v = decide(frozen, wf, final, sel, result, ledger)
    assert any("retrospective" in c for c in v.caveats)


# ---- robustness ----------------------------------------------------------------------


def test_a_narrow_peak_has_low_parameter_stability() -> None:
    def spike(p: dict[str, str]) -> D:
        return D("0.004") if (p["fast"], p["slow"]) == ("3", "8") else D("0.0005")

    ev = evaluator_with(rate_fn=spike)
    proto = search()
    result = run_search(proto, "grid", ev)
    chosen = result.record(result.selection.selected or "")
    sens = sensitivity(proto.space, result, proto.objectives, chosen.point, ApprovalCriteria())
    assert chosen.point == (("fast", "3"), ("slow", "8"))
    assert sens.stable_share == D(0) and sens.worst_drop is not None and sens.worst_drop > 0


def test_sensitivity_needs_enough_neighbors() -> None:
    ev = evaluator_with()
    proto = search(budget=Budget(max_trials=2))
    result = run_search(proto, "grid", ev)
    chosen = result.record(result.selection.selected or "")
    sens = sensitivity(
        proto.space, result, proto.objectives, chosen.point, ApprovalCriteria(min_neighbors=3)
    )
    assert sens.stable_share is None and (sens.undefined_reason or "").startswith("insufficient")


# ---- registry ------------------------------------------------------------------------


def model_for(p: Pipeline, version: int = 1, mode: str = "observed") -> ModelVersion:
    assert p.selection.point is not None
    return ModelVersion(
        model_id="trend-mix",
        version=version,
        strategy_versions=("trend-following@1",),
        parameters=p.selection.point,
        inputs=ModelInputs(
            dataset_manifest_hash=HASH,
            dataset_mode=mode,  # type: ignore[arg-type]
            feature_version="features@2",
            risk_policy_fingerprint="c" * 64,
            execution_model_fingerprint="d" * 64,
            protocol_hash=p.frozen.protocol_hash,
        ),
        metrics=(("oos_mean_net_return", D("0.05")),),
        limitations=("synthetic evidence only",),
        created_at=FREEZE,
    )


def test_registry_lifecycle_requires_matching_evidence() -> None:
    p = pipeline()
    reg = ModelRegistry()
    at = FREEZE + timedelta(days=1)
    reg.register(model_for(p), at, "registered after the search")
    assert reg.status("trend-mix", 1) == "research"
    with pytest.raises(RegistryError):  # a candidate needs a verdict
        reg.transition("trend-mix", 1, "candidate", at, "no evidence")
    with pytest.raises(RegistryError):  # cannot skip candidate
        reg.transition("trend-mix", 1, "approved-for-paper", at, "skip", p.verdict)
    reg.transition("trend-mix", 1, "candidate", at, "passed development", p.verdict)
    event = reg.transition("trend-mix", 1, "approved-for-paper", at, "approved", p.verdict)
    assert event.evidence == (p.verdict.verdict_hash,)
    assert reg.with_status("approved-for-paper") == [("trend-mix", 1)]
    reg.transition("trend-mix", 1, "rejected", at, "revoked after paper drift")
    with pytest.raises(RegistryError):  # rejected is terminal
        reg.transition("trend-mix", 1, "candidate", at, "again", p.verdict)
    assert [e.status for e in reg.history("trend-mix", 1)] == [
        "research",
        "candidate",
        "approved-for-paper",
        "rejected",
    ]
    reg.verify()


def test_registry_refuses_mismatched_or_weak_verdicts() -> None:
    good = pipeline()
    rejected = pipeline(evaluator_with(rate_fn=lambda p: D("-0.0004")))
    inconclusive = pipeline(mode="reconstructed")
    reg = ModelRegistry()
    at = FREEZE + timedelta(days=1)
    reg.register(model_for(good), at, "r")
    with pytest.raises(RegistryError):  # another protocol's verdict
        reg.transition("trend-mix", 1, "candidate", at, "x", rejected.verdict)
    forged = good.verdict.model_copy(update={"verdict": "approved", "dataset_mode": "observed"})
    with pytest.raises(RegistryError):  # altered verdict (hash no longer matches)
        reg.transition(
            "trend-mix", 1, "candidate", at, "x", forged.model_copy(update={"holdout_digest": None})
        )
    reg.register(model_for(good, 2, mode="reconstructed"), at, "r2")
    with pytest.raises(RegistryError):  # dataset mode disagrees
        reg.transition("trend-mix", 2, "candidate", at, "x", good.verdict)
    assert inconclusive.verdict.verdict == "inconclusive"
    with pytest.raises(ValidationError):  # a rejection needs a reason
        reg.transition("trend-mix", 1, "rejected", at, "  ")


def test_registry_versions_are_sequential_and_immutable() -> None:
    p = pipeline()
    reg = ModelRegistry()
    at = FREEZE + timedelta(days=1)
    with pytest.raises(RegistryError):
        reg.register(model_for(p, 2), at, "skips v1")
    reg.register(model_for(p), at, "v1")
    with pytest.raises(RegistryError):
        reg.register(model_for(p), at, "again v1")
    reg.register(model_for(p, 2), at, "v2")
    with pytest.raises(RegistryError):
        reg.register(model_for(p, 3), at - timedelta(days=1), "back in time")
    assert reg.model("trend-mix", 2).version == 2
    with pytest.raises(RegistryError):
        reg.status("other", 1)


def test_registry_persistence_and_tamper_detection(tmp_path: Path) -> None:
    p = pipeline()
    path = tmp_path / "registry.jsonl"
    reg = ModelRegistry(path)
    at = FREEZE + timedelta(days=1)
    reg.register(model_for(p), at, "v1")
    reg.transition("trend-mix", 1, "candidate", at, "dev", p.verdict)
    again = ModelRegistry(path)
    assert again.status("trend-mix", 1) == "candidate" and len(again.events) == 2
    path.write_text(
        path.read_text(encoding="utf-8").replace('"candidate"', '"approved-for-paper"', 1),
        encoding="utf-8",
    )
    with pytest.raises(RegistryError):
        ModelRegistry(path)


# ---- review findings -----------------------------------------------------------------


def test_the_holdout_window_is_single_touch_across_protocol_variants() -> None:
    ev = evaluator_with()
    first = freeze_validation(vprotocol(), FREEZE)
    variant = freeze_validation(vprotocol(name="val2", family_size=2), FREEZE)
    assert first.protocol_hash != variant.protocol_hash
    assert first.protocol.holdout_id() == variant.protocol.holdout_id()
    ledger = HoldoutLedger()
    for frozen in (first, variant):
        wf = run_walk_forward(frozen, ev)
        final = run_search(frozen.protocol.search, "grid", ev)
        sel = freeze_selection(frozen, final, wf, FREEZE)
        if frozen is first:
            evaluate_holdout(frozen, sel, ev, ledger, FREEZE + timedelta(hours=1))
        else:
            with pytest.raises(HoldoutAlreadyConsumed):
                evaluate_holdout(frozen, sel, ev, ledger, FREEZE + timedelta(hours=2))


def test_the_label_horizon_must_separate_development_from_the_holdout() -> None:
    with pytest.raises(ValidationError):
        vprotocol(label_horizon=timedelta(days=20))


def test_dropped_folds_cannot_hide_behind_the_good_ones() -> None:
    inner = evaluator_with()

    def unusable_early(ctx: EvaluationContext) -> TrialOutcome:
        out = inner(ctx)
        early_train = ctx.window_end - ctx.window_start == timedelta(days=120)
        if early_train and ctx.window_end <= T0 + timedelta(days=210):
            metrics = {k: v for k, v in out.metrics}
            metrics["max_drawdown"] = D("0.9")
            return out.model_copy(update={"metrics": tuple(metrics.items())})
        return out

    v = pipeline(unusable_early).verdict
    assert v.robustness.folds_evaluated < v.robustness.folds_total
    assert status_of(v, "fold_coverage") == "fail" and v.verdict == "rejected"


def test_validation_windows_must_respect_the_hard_gates() -> None:
    inner = evaluator_with()

    def deep_drawdown_oos(ctx: EvaluationContext) -> TrialOutcome:
        out = inner(ctx)
        if ctx.window_end - ctx.window_start == timedelta(days=30) and ctx.window_start < H_START:
            metrics = {k: v for k, v in out.metrics}
            metrics["max_drawdown"] = D("0.9")
            return out.model_copy(update={"metrics": tuple(metrics.items())})
        return out

    v = pipeline(deep_drawdown_oos).verdict
    assert status_of(v, "oos_gates") == "fail" and v.verdict == "rejected"


def test_a_fabricated_holdout_result_is_refused() -> None:
    p = pipeline()
    ev = evaluator_with()
    forged_base = p.verdict  # reuse a real verdict only to get a valid shape elsewhere
    assert forged_base.holdout_digest is not None
    ledger = HoldoutLedger()
    other = evaluate_holdout(p.frozen, p.selection, ev, ledger, FREEZE + timedelta(hours=5))
    outcome = other.base.outcome
    assert outcome is not None
    fake = other.model_copy(
        update={
            "base": other.base.model_copy(
                update={
                    "outcome": outcome.model_copy(
                        update={
                            "metrics": (
                                *outcome.metrics[:0],
                                ("net_return", D("0.5")),
                                *outcome.metrics[1:],
                            )
                        }
                    )
                }
            )
        }
    )
    with pytest.raises(ValueError):
        decide(p.frozen, p.wf, p.final, p.selection, fake, ledger)


def test_the_search_method_and_cache_contract_are_enforced() -> None:
    frozen = freeze_validation(vprotocol(), FREEZE)
    ev = evaluator_with()
    wf = run_walk_forward(frozen, ev)
    rand = run_search(frozen.protocol.search, "random", ev)
    with pytest.raises(SelectionError):
        freeze_selection(frozen, rand, wf, FREEZE)
    with pytest.raises(ValidationError):
        TrialOutcome(metrics=(("a", D(1)), ("a", D(2))), window_start=T0, window_end=DEV_END)
