"""Contracts of the optimization (F6.1): objectives, budget, protocol, trials.

The protocol fixes, before the first trial, the space, the objectives, the budget, the seed
and the windows. Selection is restricted to the development window: the holdout
(``holdout_start`` onward) is never given to an evaluator, and an outcome that reports a
window past ``development_end`` aborts the search. A single metric never selects: the
objectives must cover return, risk or drawdown, and stability or cost, and every candidate
first has to pass hard gates (sample size included).
"""

import hashlib
from datetime import timedelta
from decimal import Decimal
from typing import Annotated, Literal, Self

from pydantic import BaseModel, ConfigDict, Field, model_validator

from quantcore.domain.ohlcv import ExactDecimal, UTCTimestamp
from quantcore.optimization.space import ParameterSpace, Point
from quantcore.risk.contracts import Hash, Text

PROTOCOL_VERSION = "1"
CLAIM: Literal["simulated-research-selection-in-development-window-no-approval"] = (
    "simulated-research-selection-in-development-window-no-approval"
)
_Frozen = ConfigDict(frozen=True, extra="forbid", strict=True)

type Family = Literal["net_return", "risk", "drawdown", "stability", "cost"]
type Direction = Literal["maximize", "minimize"]
type DataMode = Literal["observed", "reconstructed"]
type StopReason = Literal[
    "space_exhausted", "budget_trials", "budget_seconds", "max_failures", "patience"
]


class HoldoutViolation(RuntimeError):
    """An evaluator touched data at or after the end of the development window."""


class Objective(BaseModel):
    """A metric the selection compares candidates on, with the family it belongs to."""

    model_config = _Frozen

    metric: Text
    family: Family
    direction: Direction


class Gate(BaseModel):
    """A hard feasibility threshold: a candidate failing it is never selected."""

    model_config = _Frozen

    metric: Text
    op: Literal["ge", "le"]
    threshold: ExactDecimal

    def passes(self, value: Decimal) -> bool:
        return value >= self.threshold if self.op == "ge" else value <= self.threshold


class ObjectiveSpec(BaseModel):
    """Objectives, gates and the sample-size rule, declared up front."""

    model_config = _Frozen

    objectives: Annotated[tuple[Objective, ...], Field(min_length=3)]
    gates: tuple[Gate, ...] = ()
    sample_metric: Text
    min_sample: Annotated[int, Field(ge=2)]

    @model_validator(mode="after")
    def validate_spec(self) -> Self:
        metrics = [o.metric for o in self.objectives]
        if len(set(metrics)) != len(metrics):
            raise ValueError("objective metrics are unique")
        families = {o.family for o in self.objectives}
        if len(families) < 3:
            raise ValueError("objectives must cover at least three families")
        if "net_return" not in families:
            raise ValueError("objectives must include a net return")
        if not families & {"risk", "drawdown"}:
            raise ValueError("objectives must include risk or drawdown")
        if not families & {"stability", "cost"}:
            raise ValueError("objectives must include stability or cost")
        for objective in self.objectives:
            wants_max = objective.family in {"net_return", "stability"}
            if wants_max != (objective.direction == "maximize"):
                raise ValueError(f"'{objective.metric}': {objective.family} direction is fixed")
        return self

    @property
    def metric_names(self) -> frozenset[str]:
        return frozenset(
            {o.metric for o in self.objectives}
            | {g.metric for g in self.gates}
            | {self.sample_metric}
        )

    def feasible(self, metrics: dict[str, Decimal]) -> bool:
        if metrics[self.sample_metric] < self.min_sample:
            return False
        return all(gate.passes(metrics[gate.metric]) for gate in self.gates)


class Budget(BaseModel):
    """Limits of one search; ``max_trials`` counts the points considered (cache hits too)."""

    model_config = _Frozen

    max_trials: Annotated[int, Field(ge=1)]
    max_seconds: Annotated[float, Field(gt=0)] | None = None
    max_failures: Annotated[int, Field(ge=1)] = 10
    patience: Annotated[int, Field(ge=1)] | None = None


class SearchProtocol(BaseModel):
    """Everything a search depends on, declared before its first trial."""

    model_config = _Frozen

    version: Literal["1"] = "1"
    name: Text
    evaluator_id: Text
    dataset_manifest_hash: Hash
    dataset_mode: DataMode
    space: ParameterSpace
    objectives: ObjectiveSpec
    budget: Budget
    window_start: UTCTimestamp
    development_end: UTCTimestamp
    embargo: Annotated[timedelta, Field(ge=timedelta(0))]
    holdout_start: UTCTimestamp
    holdout_end: UTCTimestamp
    seed: Annotated[int, Field(ge=0)] = 0
    claim: Literal["simulated-research-selection-in-development-window-no-approval"] = CLAIM

    @model_validator(mode="after")
    def validate_protocol(self) -> Self:
        if not self.window_start < self.development_end:
            raise ValueError("the development window has a positive length")
        if not self.development_end + self.embargo <= self.holdout_start < self.holdout_end:
            raise ValueError("the holdout starts after the development window plus the embargo")
        return self

    def fingerprint(self) -> str:
        return hashlib.sha256(self.model_dump_json().encode()).hexdigest()

    def evaluation_fingerprint(self) -> str:
        """What a single evaluation depends on; seed and budget (how many points) are not in it,
        so searches with other seeds or budgets share cached trials."""

        parts = (
            self.evaluator_id,
            self.dataset_manifest_hash,
            self.dataset_mode,
            self.space.fingerprint(),
            self.window_start.isoformat(),
            self.development_end.isoformat(),
        )
        return hashlib.sha256("|".join(parts).encode()).hexdigest()


class Scenario(BaseModel):
    """Stress multipliers the evaluator applies on top of its execution model."""

    model_config = _Frozen

    name: Text = "base"
    cost_multiplier: Annotated[ExactDecimal, Field(ge=Decimal(1))] = Decimal(1)
    latency_multiplier: Annotated[ExactDecimal, Field(ge=Decimal(1))] = Decimal(1)
    liquidity_haircut: Annotated[ExactDecimal, Field(ge=Decimal(0), lt=Decimal(1))] = Decimal(0)


BASE = Scenario()


class EvaluationContext(BaseModel):
    """What an evaluator receives: a point, the window it may read, a seed, a scenario."""

    model_config = _Frozen

    identity: Hash
    point: Point
    window_start: UTCTimestamp
    window_end: UTCTimestamp
    seed: int
    scenario: Scenario = BASE


class GroupOutcome(BaseModel):
    """Result of one pre-declared group (a regime label or an asset)."""

    model_config = _Frozen

    dimension: Literal["regime", "asset"]
    group: Text
    net_return: ExactDecimal | None
    trades: Annotated[int, Field(ge=0)]


class TrialOutcome(BaseModel):
    """What an evaluator reports; ``window_end`` is the last instant it actually read."""

    model_config = _Frozen

    metrics: tuple[tuple[Text, ExactDecimal], ...]
    window_start: UTCTimestamp
    window_end: UTCTimestamp
    scenario: Text = "base"
    groups: tuple[GroupOutcome, ...] = ()
    returns: tuple[ExactDecimal, ...] = ()

    @model_validator(mode="after")
    def validate_outcome(self) -> Self:
        names = [n for n, _ in self.metrics]
        if len(set(names)) != len(names):
            raise ValueError("metric names are unique")
        return self

    def as_dict(self) -> dict[str, Decimal]:
        return dict(self.metrics)


class TrialRecord(BaseModel):
    """One evaluation, persisted: the outcome or the failure, with time and resources."""

    model_config = _Frozen

    version: Literal["1"] = "1"
    identity: Hash
    experiment_id: Hash
    point: Point
    status: Literal["ok", "failed"]
    outcome: TrialOutcome | None = None
    failure: Text | None = None
    elapsed_seconds: Annotated[float, Field(ge=0)] = 0.0
    cpu_seconds: Annotated[float, Field(ge=0)] = 0.0
    peak_memory_bytes: Annotated[int, Field(ge=0)] | None = None
    record_hash: Text = ""

    @model_validator(mode="after")
    def validate_record(self) -> Self:
        if (self.status == "ok") != (self.outcome is not None) or (self.status == "ok") == (
            self.failure is not None
        ):
            raise ValueError("an ok record has an outcome, a failed one has a failure")
        return self

    def compute_hash(self) -> str:
        return hashlib.sha256(
            self.model_copy(update={"record_hash": ""}).model_dump_json().encode()
        ).hexdigest()

    def sealed(self) -> Self:
        return self.model_copy(update={"record_hash": self.compute_hash()})

    def decision_digest(self) -> str:
        """Hash of what the selection depends on (no timings or resources)."""

        body = self.model_copy(
            update={
                "elapsed_seconds": 0.0,
                "cpu_seconds": 0.0,
                "peak_memory_bytes": None,
                "record_hash": "",
            }
        )
        return hashlib.sha256(body.model_dump_json().encode()).hexdigest()


def trial_identity(
    protocol: SearchProtocol,
    point: Point,
    *,
    window_start: str,
    window_end: str,
    scenario: Scenario = BASE,
) -> str:
    """Identity of an evaluation: protocol, point, window and scenario (same -> cache hit)."""

    body = "|".join(
        [
            protocol.evaluation_fingerprint(),
            ";".join(f"{k}={v}" for k, v in point),
            window_start,
            window_end,
            scenario.model_dump_json(),
        ]
    )
    return hashlib.sha256(body.encode()).hexdigest()
