"""Validation protocol (F6.2): everything declared and hashed before the holdout is read.

The protocol carries the search protocol, the walk-forward layout, the point-in-time
universe, the predefined benchmarks, the stress scenarios and the approval criteria. Freezing
records the hash and the moment; the criteria cannot be changed after the fact without a new
hash, and ``HoldoutLedger`` ties every holdout access to that hash.
"""

import hashlib
from datetime import datetime, timedelta
from decimal import Decimal
from typing import Annotated, Literal, Self

from pydantic import BaseModel, ConfigDict, Field, model_validator

from quantcore.domain.ohlcv import ExactDecimal, UTCTimestamp
from quantcore.optimization.contracts import Scenario, SearchProtocol
from quantcore.optimization.search import Method
from quantcore.risk.contracts import Fraction, Hash, Text
from quantcore.validation.splits import WalkMode

PROTOCOL_VERSION = "1"
CLAIM: Literal["simulated-research-validation-eligibility-for-paper-only-not-real-performance"] = (
    "simulated-research-validation-eligibility-for-paper-only-not-real-performance"
)
_Frozen = ConfigDict(frozen=True, extra="forbid", strict=True)

type Benchmark = Literal["buy_and_hold", "cash", "exposure_matched"]


class ApprovalCriteria(BaseModel):
    """Thresholds that classify the evidence as approved, rejected or inconclusive.

    A figure *below the sample minimum* (folds, trades, neighbours) leaves the check
    undefined, which keeps the verdict inconclusive; a computable figure on the wrong side
    of its threshold rejects.
    """

    model_config = _Frozen

    min_folds: Annotated[int, Field(ge=3)] = 4
    min_fold_coverage: Fraction = Decimal("0.8")
    min_oos_trades: Annotated[int, Field(ge=2)] = 30
    min_holdout_trades: Annotated[int, Field(ge=2)] = 20
    min_oos_net_return: ExactDecimal = Decimal(0)
    min_holdout_net_return: ExactDecimal = Decimal(0)
    min_efficiency: Fraction = Decimal("0.5")
    max_free_parameters: Annotated[int, Field(ge=1)] = 6
    min_stable_share: Fraction = Decimal("0.6")
    min_neighbors: Annotated[int, Field(ge=1)] = 2
    sensitivity_tolerance: Fraction = Decimal("0.25")
    max_adjusted_p: Fraction = Decimal("0.05")
    stress_floor: ExactDecimal = Decimal(0)
    min_groups: Annotated[int, Field(ge=1)] = 2
    min_group_trades: Annotated[int, Field(ge=1)] = 5
    min_positive_group_share: Fraction = Decimal("0.5")


class ValidationProtocol(BaseModel):
    model_config = _Frozen

    version: Literal["1"] = "1"
    name: Text
    search: SearchProtocol
    method: Method = "random"
    mode: WalkMode = "rolling"
    train_length: Annotated[timedelta, Field(gt=timedelta(0))]
    validation_length: Annotated[timedelta, Field(gt=timedelta(0))]
    step: Annotated[timedelta, Field(gt=timedelta(0))]
    label_horizon: Annotated[timedelta, Field(ge=timedelta(0))]
    universe: Annotated[tuple[Text, ...], Field(min_length=1)]
    universe_hash: Hash
    benchmarks: Annotated[tuple[Benchmark, ...], Field(min_length=1)]
    stress: Annotated[tuple[Scenario, ...], Field(min_length=1)]
    family_size: Annotated[int, Field(ge=1)] = 1
    criteria: ApprovalCriteria = ApprovalCriteria()
    confidence: Fraction = Decimal("0.95")
    resamples: Annotated[int, Field(ge=200, le=20000)] = 2000
    seed: Annotated[int, Field(ge=0)] = 0
    claim: Literal[
        "simulated-research-validation-eligibility-for-paper-only-not-real-performance"
    ] = CLAIM

    @model_validator(mode="after")
    def validate_protocol(self) -> Self:
        if tuple(sorted(set(self.universe))) != self.universe:
            raise ValueError("the universe is sorted and unique")
        if len(set(self.benchmarks)) != len(self.benchmarks):
            raise ValueError("benchmarks are unique")
        names = [s.name for s in self.stress]
        if len(set(names)) != len(names) or "base" in names:
            raise ValueError("stress scenarios are unique and do not redefine 'base'")
        if not any(s.cost_multiplier >= 2 for s in self.stress):
            raise ValueError("at least one stress scenario at twice the costs or more")
        if self.step < self.validation_length:
            raise ValueError("step is at least the validation length")
        if not Decimal("0.5") <= self.confidence < 1:
            raise ValueError("confidence must lie in [0.5, 1)")
        gap = self.search.holdout_start - self.search.development_end
        if gap < self.label_horizon + self.search.embargo:
            raise ValueError(
                "the holdout starts too soon: label horizon plus embargo must separate it"
            )
        return self

    def holdout_id(self) -> str:
        """Identity of the holdout itself: another protocol on the same data is the same holdout."""

        s = self.search
        parts = (
            s.dataset_manifest_hash,
            s.holdout_start.isoformat(),
            s.holdout_end.isoformat(),
            self.universe_hash,
            s.evaluator_id,
        )
        return hashlib.sha256("|".join(parts).encode()).hexdigest()

    def fingerprint(self) -> str:
        return hashlib.sha256(self.model_dump_json().encode()).hexdigest()


class FrozenValidation(BaseModel):
    """A protocol with its hash and the moment it was frozen."""

    model_config = _Frozen

    protocol: ValidationProtocol
    frozen_at: UTCTimestamp
    protocol_hash: Hash

    @model_validator(mode="after")
    def validate_frozen(self) -> Self:
        if self.protocol.fingerprint() != self.protocol_hash:
            raise ValueError("the protocol changed after it was frozen")
        return self


def freeze_validation(protocol: ValidationProtocol, frozen_at: datetime) -> FrozenValidation:
    return FrozenValidation(
        protocol=protocol, frozen_at=frozen_at, protocol_hash=protocol.fingerprint()
    )
