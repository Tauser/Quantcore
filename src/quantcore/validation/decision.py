"""Approval, rejection or inconclusive verdict from predefined criteria (F6.2).

Each check is ``pass``, ``fail`` or ``undefined`` (not enough evidence to compute it). Any
``fail`` rejects; otherwise any ``undefined`` leaves the verdict inconclusive; only when
every check passes is the verdict ``approved``. Two caps hold regardless of the figures:
a *reconstructed* dataset is never confirmatory (F5.1), and a holdout that was not revealed
leaves the holdout checks undefined. ``approved`` means *eligible to be tried in paper
trading* (the registry status ``approved-for-paper``), not a performance claim and never
permission to trade real money. No result forces an approval.
"""

import hashlib
from collections.abc import Sequence
from decimal import Decimal
from typing import Literal

from pydantic import BaseModel, ConfigDict

from quantcore.domain.ohlcv import ExactDecimal
from quantcore.optimization.search import SearchResult
from quantcore.risk.contracts import Hash, Text
from quantcore.validation.protocol import FrozenValidation
from quantcore.validation.robustness import Robustness, assess
from quantcore.validation.walk_forward import (
    FrozenSelection,
    HoldoutLedger,
    HoldoutResult,
    WalkForwardResult,
    WindowResult,
)

_Frozen = ConfigDict(frozen=True, extra="forbid", strict=True)
type Status = Literal["pass", "fail", "undefined"]
type Verdict = Literal["approved", "rejected", "inconclusive"]
CLAIM: Literal["eligible-for-paper-trading-only-simulated-evidence-not-real-performance"] = (
    "eligible-for-paper-trading-only-simulated-evidence-not-real-performance"
)


class Check(BaseModel):
    model_config = _Frozen

    name: Text
    status: Status
    value: ExactDecimal | None
    threshold: ExactDecimal | None
    note: Text


class ValidationVerdict(BaseModel):
    model_config = _Frozen

    version: Literal["1"] = "1"
    verdict: Verdict
    checks: tuple[Check, ...]
    caveats: tuple[Text, ...]
    protocol_hash: Hash
    selection_hash: Hash
    walk_forward_hash: Hash
    holdout_digest: Hash | None
    selected_point: tuple[tuple[Text, Text], ...] | None
    dataset_mode: Text
    robustness: Robustness
    claim: Literal["eligible-for-paper-trading-only-simulated-evidence-not-real-performance"] = (
        CLAIM
    )
    verdict_hash: Text = ""

    def compute_hash(self) -> str:
        body = self.model_copy(update={"verdict_hash": ""})
        return hashlib.sha256(body.model_dump_json().encode()).hexdigest()


def _check(
    name: str,
    value: Decimal | None,
    threshold: Decimal | None,
    *,
    ok: bool | None,
    note: str,
) -> Check:
    status: Status = "undefined" if ok is None else ("pass" if ok else "fail")
    return Check(name=name, status=status, value=value, threshold=threshold, note=note)


def _stress_floor(
    rows: Sequence[Decimal | None], floor: Decimal
) -> tuple[Decimal | None, bool | None]:
    if not rows or any(v is None for v in rows):
        return None, None
    worst = min(v for v in rows if v is not None)
    return worst, worst >= floor


def _holdout_returns(
    holdout: HoldoutResult | None,
) -> tuple[WindowResult | None, list[Decimal | None]]:
    if holdout is None:
        return None, []
    rows: list[Decimal | None] = []
    for item in holdout.stress:
        rows.append(item.outcome.as_dict().get("net_return") if item.outcome else None)
    return holdout.base, rows


def decide(
    frozen: FrozenValidation,
    walk_forward: WalkForwardResult,
    final_search: SearchResult,
    selection: FrozenSelection,
    holdout: HoldoutResult | None,
    ledger: HoldoutLedger,
) -> ValidationVerdict:
    """Classify the evidence against the criteria frozen in the protocol."""

    p = frozen.protocol
    c = p.criteria
    if selection.validation_hash != frozen.protocol_hash:
        raise ValueError("the selection belongs to another protocol")
    if selection.walk_forward_hash != walk_forward.result_hash:
        raise ValueError("the selection was frozen from another walk-forward")
    if selection.search_hash != final_search.determinism_hash:
        raise ValueError("the selection was frozen from another search")
    if holdout is not None:
        if holdout.selection_hash != selection.selection_hash:
            raise ValueError("the holdout was read for another selection")
        if holdout.validation_hash != frozen.protocol_hash or not ledger.completed(
            p.holdout_id(), holdout.digest(), selection.selection_hash
        ):
            raise ValueError("the holdout result is not the one the ledger recorded")
    if walk_forward.result_hash != walk_forward.compute_hash():
        raise ValueError("the walk-forward result was altered")
    r = assess(p, walk_forward, final_search, selection.point)
    checks: list[Check] = []

    checks.append(
        _check(
            "data_mode",
            None,
            None,
            ok=True if p.search.dataset_mode == "observed" else None,
            note=f"dataset mode '{p.search.dataset_mode}'; reconstructed is never confirmatory",
        )
    )
    checks.append(
        _check(
            "selection",
            None,
            None,
            ok=True if selection.point is not None else None,
            note="a candidate passed the gates in the development window"
            if selection.point is not None
            else "no candidate passed the gates and the sample rule: nothing to validate",
        )
    )
    coverage = Decimal(r.folds_evaluated) / Decimal(max(1, r.folds_total))
    checks.append(
        _check(
            "fold_coverage",
            coverage,
            c.min_fold_coverage,
            ok=coverage >= c.min_fold_coverage,
            note="folds without a candidate or with a failed OOS count against the model",
        )
    )
    gate_failures = sum(
        1
        for f in walk_forward.folds
        if f.oos is not None
        and f.oos.outcome is not None
        and not all(g.passes(f.oos.outcome.as_dict()[g.metric]) for g in p.search.objectives.gates)
    )
    checks.append(
        _check(
            "oos_gates",
            Decimal(gate_failures),
            Decimal(0),
            ok=(gate_failures == 0) if r.folds_evaluated else None,
            note="validation windows breaking a hard gate of the search (e.g. drawdown)",
        )
    )
    checks.append(
        _check(
            "folds_evaluated",
            Decimal(r.folds_evaluated),
            Decimal(c.min_folds),
            ok=True if r.folds_evaluated >= c.min_folds else None,
            note=f"{r.folds_selected} of {r.folds_total} folds selected a candidate",
        )
    )
    checks.append(
        _check(
            "oos_trades",
            Decimal(r.oos_trades),
            Decimal(c.min_oos_trades),
            ok=True if r.oos_trades >= c.min_oos_trades else None,
            note="closed trades summed over the validation windows",
        )
    )
    enough = r.folds_evaluated >= c.min_folds
    checks.append(
        _check(
            "oos_mean_net_return",
            r.oos_mean_net_return,
            c.min_oos_net_return,
            ok=(r.oos_mean_net_return > c.min_oos_net_return)
            if enough and r.oos_mean_net_return is not None
            else None,
            note="mean over folds, net of the simulated costs",
        )
    )
    low = r.interval.low
    checks.append(
        _check(
            "oos_interval_low",
            low,
            Decimal(0),
            ok=(low > 0) if low is not None else None,
            note=r.interval.undefined_reason
            or f"{r.interval.method}, confidence {r.interval.confidence}",
        )
    )
    checks.append(
        _check(
            "adjusted_p",
            r.adjusted_p,
            c.max_adjusted_p,
            ok=(r.adjusted_p <= c.max_adjusted_p) if r.adjusted_p is not None else None,
            note=f"bootstrap p x {r.candidates} candidates x family {p.family_size} (Bonferroni)",
        )
    )
    checks.append(
        _check(
            "efficiency",
            r.efficiency,
            c.min_efficiency,
            ok=(r.efficiency >= c.min_efficiency) if r.efficiency is not None else None,
            note=r.efficiency_reason or "per-day mean OOS over per-day mean in-sample net return",
        )
    )
    sens = r.sensitivity
    checks.append(
        _check(
            "parameter_stability",
            sens.stable_share,
            c.min_stable_share,
            ok=(sens.stable_share >= c.min_stable_share) if sens.stable_share is not None else None,
            note=sens.undefined_reason
            or f"{len(sens.neighbors)} of {sens.declared} neighbors evaluated",
        )
    )
    checks.append(
        _check(
            "complexity",
            Decimal(r.free_parameters),
            Decimal(c.max_free_parameters),
            ok=r.free_parameters <= c.max_free_parameters,
            note="free parameters of the space",
        )
    )
    worst, stress_ok = _stress_floor([s.mean_net_return for s in r.stress], c.stress_floor)
    checks.append(
        _check(
            "stress_oos",
            worst,
            c.stress_floor,
            ok=stress_ok if enough else None,
            note="worst mean OOS net return across the declared stress scenarios",
        )
    )
    qualified = [
        g for g in r.groups if g.trades >= c.min_group_trades and g.mean_net_return is not None
    ]
    share: Decimal | None = None
    group_ok: bool | None = None
    if len(qualified) >= c.min_groups:
        share = Decimal(sum(1 for g in qualified if (g.mean_net_return or 0) > 0)) / len(qualified)
        group_ok = share >= c.min_positive_group_share
    checks.append(
        _check(
            "groups_positive_share",
            share,
            c.min_positive_group_share,
            ok=group_ok,
            note=f"{len(qualified)} regime/asset groups with at least {c.min_group_trades} trades",
        )
    )

    base, stress_rows = _holdout_returns(holdout)
    h_net = base.outcome.as_dict().get("net_return") if base and base.outcome else None
    h_trades = (
        int(base.outcome.as_dict()[p.search.objectives.sample_metric])
        if base and base.outcome
        else None
    )
    h_ok: bool | None = None
    if h_net is not None and h_trades is not None and h_trades >= c.min_holdout_trades:
        gates = (
            p.search.objectives.feasible(base.outcome.as_dict()) if base and base.outcome else False
        )
        h_ok = h_net > c.min_holdout_net_return and gates
    checks.append(
        _check(
            "holdout_net_return",
            h_net,
            c.min_holdout_net_return,
            ok=h_ok,
            note="not revealed"
            if holdout is None
            else (
                "the holdout evaluation failed"
                if base is not None and base.status == "failed"
                else f"{h_trades} trades; the gates of the search apply as well"
            ),
        )
    )
    h_worst, h_stress_ok = _stress_floor(stress_rows, c.stress_floor)
    checks.append(
        _check(
            "stress_holdout",
            h_worst,
            c.stress_floor,
            ok=h_stress_ok if h_ok is not None else None,
            note="worst holdout net return across the declared stress scenarios",
        )
    )
    single = holdout is not None and ledger.consumed(p.holdout_id())
    reveals = sum(
        1 for e in ledger.entries if e.holdout_id == p.holdout_id() and e.phase == "opened"
    )
    checks.append(
        _check(
            "holdout_single_touch",
            Decimal(reveals),
            Decimal(1),
            ok=(reveals == 1) if single else None,
            note="the ledger shows exactly one reveal of the holdout",
        )
    )

    statuses = {k.status for k in checks}
    verdict: Verdict = (
        "rejected"
        if "fail" in statuses
        else ("inconclusive" if "undefined" in statuses else "approved")
    )
    caveats = [
        "Simulated evidence: not real performance and not a forecast.",
        "Approved means eligible for paper trading, never for real money.",
        f"Declared benchmarks ({', '.join(p.benchmarks)}) and universe are references for the F5.3 "
        "reports; this verdict does not evaluate excess over them.",
        f"{len(checks)} pre-declared checks; selection among {r.candidates} candidates is "
        "corrected conservatively (Bonferroni).",
    ]
    if p.search.dataset_mode == "reconstructed":
        caveats.append("Reconstructed dataset: its premise is declared; it never approves.")
    if holdout is not None and p.search.holdout_end <= frozen.frozen_at:
        caveats.append(
            "The holdout window already existed when the protocol was frozen: a retrospective "
            "out-of-sample test, not prospective evidence."
        )
    out = ValidationVerdict(
        verdict=verdict,
        checks=tuple(checks),
        caveats=tuple(caveats),
        protocol_hash=frozen.protocol_hash,
        selection_hash=selection.selection_hash,
        walk_forward_hash=walk_forward.result_hash,
        holdout_digest=holdout.digest() if holdout else None,
        selected_point=selection.point,
        dataset_mode=p.search.dataset_mode,
        robustness=r,
    )
    return out.model_copy(update={"verdict_hash": out.compute_hash()})
