"""Walk-forward, final selection and the single-touch holdout (F6.2).

Per fold the search of F6.1 runs on the *train* window only (the validation window plays the
role of its sealed holdout), the winner is frozen, and only then is it evaluated on the
validation window, under the base scenario and every declared stress scenario. Folds without
a feasible candidate stay in the result as such. The final selection searches the whole
development window; its parameters are frozen *before* the holdout is touched, and the
``HoldoutLedger`` allows exactly one reveal per protocol hash: every attempt, granted or
denied, is recorded, and a reveal whose evaluation fails still counts as used.
"""

import hashlib
from collections.abc import Callable
from datetime import datetime
from pathlib import Path
from typing import Annotated, Literal, Self

from pydantic import BaseModel, ConfigDict, Field, model_validator

from quantcore.domain.ohlcv import UTCTimestamp
from quantcore.optimization.contracts import (
    BASE,
    EvaluationContext,
    HoldoutViolation,
    Scenario,
    SearchProtocol,
    TrialOutcome,
)
from quantcore.optimization.log import TrialLog, append_line, read_lines
from quantcore.optimization.search import Evaluator, SearchResult, run_search
from quantcore.optimization.space import Point
from quantcore.risk.contracts import Hash, Text
from quantcore.validation.protocol import FrozenValidation
from quantcore.validation.splits import Fold, walk_forward_folds

_Frozen = ConfigDict(frozen=True, extra="forbid", strict=True)


class ValidationFlowError(RuntimeError):
    """Base of the validation-flow errors."""


class SelectionError(ValidationFlowError):
    """The selection cannot be frozen or does not match the protocol."""


class HoldoutError(ValidationFlowError):
    """The holdout reveal was refused."""


class HoldoutAlreadyConsumed(HoldoutError):
    """The holdout of this protocol was already revealed once."""


class WindowResult(BaseModel):
    """One evaluation of a frozen point on a window, under one scenario."""

    model_config = _Frozen

    scenario: Text
    window_start: UTCTimestamp
    window_end: UTCTimestamp
    status: Literal["ok", "failed"]
    outcome: TrialOutcome | None = None
    failure: Text | None = None

    @model_validator(mode="after")
    def validate_result(self) -> Self:
        if (self.status == "ok") != (self.outcome is not None):
            raise ValueError("an ok result has an outcome")
        return self

    def digest(self) -> str:
        return hashlib.sha256(self.model_dump_json().encode()).hexdigest()


def evaluate_window(
    evaluator: Evaluator,
    protocol: SearchProtocol,
    point: Point,
    start: datetime,
    end: datetime,
    scenario: Scenario = BASE,
) -> WindowResult:
    """Evaluate ``point`` on ``[start, end)``; reading past ``end`` is a violation."""

    identity = hashlib.sha256(
        "|".join(
            [
                protocol.evaluation_fingerprint(),
                ";".join(f"{k}={v}" for k, v in point),
                start.isoformat(),
                end.isoformat(),
                scenario.model_dump_json(),
            ]
        ).encode()
    ).hexdigest()
    context = EvaluationContext(
        identity=identity,
        point=tuple(point),
        window_start=start,
        window_end=end,
        seed=int(identity[:15], 16),
        scenario=scenario,
    )
    try:
        outcome = evaluator(context)
    except HoldoutViolation:
        raise
    except Exception as exc:
        message = " ".join(str(exc).split())[:120]
        failure = f"{type(exc).__name__}: {message}" if message else type(exc).__name__
        return WindowResult(
            scenario=scenario.name,
            window_start=start,
            window_end=end,
            status="failed",
            failure=failure,
        )
    if outcome.window_end > end or outcome.window_start < start:
        raise HoldoutViolation("the evaluator read outside the window it was given")
    missing = protocol.objectives.metric_names - set(dict(outcome.metrics))
    if outcome.scenario != scenario.name or missing:
        reason = "scenario_mismatch" if outcome.scenario != scenario.name else "missing_metrics"
        return WindowResult(
            scenario=scenario.name,
            window_start=start,
            window_end=end,
            status="failed",
            failure=reason,
        )
    return WindowResult(
        scenario=scenario.name, window_start=start, window_end=end, status="ok", outcome=outcome
    )


class FoldResult(BaseModel):
    model_config = _Frozen

    fold: Fold
    search_hash: Hash
    trials: int
    feasible: int
    selected_point: Point | None
    in_sample: TrialOutcome | None
    oos: WindowResult | None
    stress: tuple[WindowResult, ...]


class WalkForwardResult(BaseModel):
    model_config = _Frozen

    protocol_hash: Hash
    folds: tuple[FoldResult, ...]
    result_hash: Text = ""

    def compute_hash(self) -> str:
        body = self.model_copy(update={"result_hash": ""})
        return hashlib.sha256(body.model_dump_json().encode()).hexdigest()


def fold_protocol(base: SearchProtocol, fold: Fold) -> SearchProtocol:
    """The search protocol of one fold: train as development, validation as its holdout."""

    return SearchProtocol.model_validate(
        {
            **dict(base),
            "name": f"{base.name}#fold{fold.index}",
            "window_start": fold.train.start,
            "development_end": fold.train.end,
            "embargo": fold.gap,
            "holdout_start": fold.validation.start,
            "holdout_end": fold.validation.end,
        }
    )


def run_walk_forward(
    frozen: FrozenValidation,
    evaluator: Evaluator,
    *,
    log_factory: Callable[[int], TrialLog] | None = None,
) -> WalkForwardResult:
    """Search on each train window, freeze, then evaluate on its validation window."""

    p = frozen.protocol
    base = p.search
    folds = walk_forward_folds(
        base.window_start,
        base.development_end,
        mode=p.mode,
        train_length=p.train_length,
        validation_length=p.validation_length,
        step=p.step,
        label_horizon=p.label_horizon,
        embargo=base.embargo,
    )
    results: list[FoldResult] = []
    for fold in folds:
        sp = fold_protocol(base, fold)
        found = run_search(
            sp, p.method, evaluator, log=log_factory(fold.index) if log_factory else None
        )
        chosen = found.selection.selected
        point: Point | None = None
        in_sample: TrialOutcome | None = None
        oos: WindowResult | None = None
        stress: tuple[WindowResult, ...] = ()
        if chosen is not None:
            record = found.record(chosen)
            point, in_sample = record.point, record.outcome
            start, end = fold.validation.start, fold.validation.end
            oos = evaluate_window(evaluator, sp, point, start, end)
            stress = tuple(evaluate_window(evaluator, sp, point, start, end, s) for s in p.stress)
        results.append(
            FoldResult(
                fold=fold,
                search_hash=found.determinism_hash,
                trials=len(found.records),
                feasible=len(found.selection.feasible),
                selected_point=point,
                in_sample=in_sample,
                oos=oos,
                stress=stress,
            )
        )
    out = WalkForwardResult(protocol_hash=frozen.protocol_hash, folds=tuple(results))
    return out.model_copy(update={"result_hash": out.compute_hash()})


class FrozenSelection(BaseModel):
    """The development choice, frozen before the holdout is read."""

    model_config = _Frozen

    validation_hash: Hash
    point: Point | None
    selection_identity: Hash | None
    search_hash: Hash
    walk_forward_hash: Hash
    frozen_at: UTCTimestamp
    selection_hash: Hash

    @staticmethod
    def digest(
        validation_hash: str,
        point: Point | None,
        identity: str | None,
        search_hash: str,
        walk_forward_hash: str,
        frozen_at: datetime,
    ) -> str:
        body = "|".join(
            [
                validation_hash,
                ";".join(f"{k}={v}" for k, v in point) if point else "none",
                identity or "none",
                search_hash,
                walk_forward_hash,
                frozen_at.isoformat(),
            ]
        )
        return hashlib.sha256(body.encode()).hexdigest()

    @model_validator(mode="after")
    def validate_selection(self) -> Self:
        expected = self.digest(
            self.validation_hash,
            self.point,
            self.selection_identity,
            self.search_hash,
            self.walk_forward_hash,
            self.frozen_at,
        )
        if expected != self.selection_hash:
            raise ValueError("the frozen selection was altered")
        return self


def freeze_selection(
    frozen: FrozenValidation,
    final_search: SearchResult,
    walk_forward: WalkForwardResult,
    frozen_at: datetime,
) -> FrozenSelection:
    """Freeze the final choice (from the full development window) after the walk-forward."""

    if final_search.experiment_id != frozen.protocol.search.fingerprint():
        raise SelectionError("the search is not the one the protocol declares")
    if final_search.method != frozen.protocol.method:
        raise SelectionError("the search method is not the one the protocol declares")
    if walk_forward.protocol_hash != frozen.protocol_hash or (
        walk_forward.result_hash != walk_forward.compute_hash()
    ):
        raise SelectionError("the walk-forward result does not belong to this protocol")
    if frozen_at < frozen.frozen_at:
        raise SelectionError("a selection cannot be frozen before its protocol")
    chosen = final_search.selection.selected
    point = final_search.record(chosen).point if chosen else None
    digest = FrozenSelection.digest(
        frozen.protocol_hash,
        point,
        chosen,
        final_search.determinism_hash,
        walk_forward.result_hash,
        frozen_at,
    )
    return FrozenSelection(
        validation_hash=frozen.protocol_hash,
        point=point,
        selection_identity=chosen,
        search_hash=final_search.determinism_hash,
        walk_forward_hash=walk_forward.result_hash,
        frozen_at=frozen_at,
        selection_hash=digest,
    )


class HoldoutAccess(BaseModel):
    """One line of the ledger: an attempt to read the holdout, chained by hash."""

    model_config = _Frozen

    seq: Annotated[int, Field(ge=1)]
    validation_hash: Hash
    holdout_id: Hash
    selection_hash: Hash
    requested_at: UTCTimestamp
    phase: Literal["opened", "completed", "denied"]
    reason: Text
    outcome_digest: Hash | None = None
    previous_hash: Text
    entry_hash: Text = ""

    def compute_hash(self) -> str:
        body = self.model_copy(update={"entry_hash": ""})
        return hashlib.sha256(body.model_dump_json().encode()).hexdigest()


GENESIS = "0" * 64


class HoldoutLedger:
    """Append-only, hash-chained record of every holdout access."""

    def __init__(self, path: Path | None = None) -> None:
        self._path = path
        self.entries: list[HoldoutAccess] = []
        if path is not None:
            for number, text in read_lines(path):
                try:
                    self.entries.append(HoldoutAccess.model_validate_json(text))
                except ValueError as exc:
                    raise HoldoutError(f"ledger line {number} is unreadable") from exc
        self.verify()

    def verify(self) -> None:
        previous = GENESIS
        for index, entry in enumerate(self.entries, start=1):
            if (
                entry.seq != index
                or entry.previous_hash != previous
                or entry.entry_hash != entry.compute_hash()
            ):
                raise HoldoutError(f"ledger entry {index} breaks the chain")
            previous = entry.entry_hash

    def consumed(self, holdout_id: str) -> bool:
        """Whether this holdout (data window, not protocol) was ever opened."""

        return any(
            e.holdout_id == holdout_id and e.phase in {"opened", "completed"} for e in self.entries
        )

    def completed(self, holdout_id: str, digest: str, selection_hash: str) -> bool:
        return any(
            e.holdout_id == holdout_id
            and e.phase == "completed"
            and e.outcome_digest == digest
            and e.selection_hash == selection_hash
            for e in self.entries
        )

    def append(
        self,
        validation_hash: str,
        holdout_id: str,
        selection_hash: str,
        requested_at: datetime,
        phase: Literal["opened", "completed", "denied"],
        reason: str,
        outcome_digest: str | None = None,
    ) -> HoldoutAccess:
        previous = self.entries[-1].entry_hash if self.entries else GENESIS
        entry = HoldoutAccess(
            seq=len(self.entries) + 1,
            validation_hash=validation_hash,
            holdout_id=holdout_id,
            selection_hash=selection_hash,
            requested_at=requested_at,
            phase=phase,
            reason=reason,
            outcome_digest=outcome_digest,
            previous_hash=previous,
        )
        entry = entry.model_copy(update={"entry_hash": entry.compute_hash()})
        if self._path is not None:
            append_line(self._path, entry.model_dump_json())
        self.entries.append(entry)
        return entry


class HoldoutResult(BaseModel):
    model_config = _Frozen

    validation_hash: Hash
    selection_hash: Hash
    base: WindowResult
    stress: tuple[WindowResult, ...]
    access_hash: Hash

    def digest(self) -> str:
        parts = [self.base.digest(), *(s.digest() for s in self.stress)]
        return hashlib.sha256("|".join(parts).encode()).hexdigest()


def evaluate_holdout(
    frozen: FrozenValidation,
    selection: FrozenSelection,
    evaluator: Evaluator,
    ledger: HoldoutLedger,
    requested_at: datetime,
) -> HoldoutResult:
    """Read the holdout once: after the freeze, with the frozen point, never again."""

    def deny(reason: str, error: type[HoldoutError] = HoldoutError) -> HoldoutError:
        ledger.append(
            frozen.protocol_hash,
            frozen.protocol.holdout_id(),
            selection.selection_hash,
            requested_at,
            "denied",
            reason,
        )
        return error(reason)

    if selection.validation_hash != frozen.protocol_hash:
        raise deny("the selection belongs to another protocol")
    if requested_at < selection.frozen_at:
        raise deny("the holdout was requested before the selection was frozen")
    if selection.point is None:
        raise deny("nothing was selected in development: there is nothing to evaluate")
    if ledger.consumed(frozen.protocol.holdout_id()):
        raise deny("the holdout of this protocol was already revealed", HoldoutAlreadyConsumed)
    opened = ledger.append(
        frozen.protocol_hash,
        frozen.protocol.holdout_id(),
        selection.selection_hash,
        requested_at,
        "opened",
        "reveal started",
    )
    sp = frozen.protocol.search
    start, end = sp.holdout_start, sp.holdout_end
    base = evaluate_window(evaluator, sp, selection.point, start, end)
    stress = tuple(
        evaluate_window(evaluator, sp, selection.point, start, end, s)
        for s in frozen.protocol.stress
    )
    result = HoldoutResult(
        validation_hash=frozen.protocol_hash,
        selection_hash=selection.selection_hash,
        base=base,
        stress=stress,
        access_hash=opened.entry_hash,
    )
    ledger.append(
        frozen.protocol_hash,
        frozen.protocol.holdout_id(),
        selection.selection_hash,
        requested_at,
        "completed",
        "reveal completed" if base.status == "ok" else "reveal completed with a failed evaluation",
        result.digest(),
    )
    return result
