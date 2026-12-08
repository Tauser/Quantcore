"""Contracts of the Event Study Engine (05.4): pre-registered protocol and events.

A protocol fixes, before the holdout is read, the hypothesis and its null, the primary
outcome, universe, windows, benchmark, controls, test family and decision thresholds.
Freezing hashes the protocol and records when; holdout events that were already
observable at that moment are not out-of-sample and are excluded. Nothing here claims
causality: a result is an association under the declared design.
"""

import hashlib
from datetime import datetime, timedelta
from decimal import Decimal
from typing import Annotated, Literal, Self

from pydantic import BaseModel, ConfigDict, Field, model_validator

from quantcore.domain.ohlcv import UTCTimestamp
from quantcore.risk.contracts import Fraction, Hash, Positive, Text

PROTOCOL_VERSION = "1"
type Claim = Literal["association-under-declared-design-no-causal-claim"]
CLAIM: Claim = "association-under-declared-design-no-causal-claim"
_Frozen = ConfigDict(frozen=True, extra="forbid", strict=True)

type OutcomeKind = Literal["forward_return", "abs_forward_return", "variance_ratio", "volume_ratio"]
type Benchmark = Literal["matched_controls", "estimation_mean"]
type Direction = Literal["positive", "negative", "two_sided"]
type DataMode = Literal["observed", "reconstructed", "synthetic"]

#: Closed vocabulary of reasons an event leaves a sample (nothing is dropped silently).
EXCLUSIONS = (
    "duplicate_event_id",
    "unknown_key",
    "other_exposure",
    "outside_period",
    "embargo",
    "pre_freeze",
    "overlap",
    "covariate_unavailable",
    "estimation_unavailable",
    "outcome_unavailable",
    "no_matched_controls",
)


class FamilySpec(BaseModel):
    """The family of tests whose multiplicity is corrected together."""

    model_config = _Frozen

    family_id: Text
    members: Annotated[tuple[Text, ...], Field(min_length=1)]
    correction: Literal["holm", "benjamini_hochberg"] = "holm"

    @model_validator(mode="after")
    def validate_family(self) -> Self:
        if tuple(sorted(set(self.members))) != self.members:
            raise ValueError("family members are sorted and unique")
        return self


class HypothesisProtocol(BaseModel):
    """Everything a study depends on, declared before the holdout is evaluated."""

    model_config = _Frozen

    version: Literal["1"] = "1"
    protocol_id: Text
    hypothesis_id: Text
    hypothesis: Text
    null_hypothesis: Text
    direction: Direction
    outcome_kind: OutcomeKind
    outcome_definition: Text
    exposure: Text
    universe: Annotated[tuple[Text, ...], Field(min_length=1)]
    inclusion: Annotated[tuple[Text, ...], Field(min_length=1)]
    exclusion: tuple[Text, ...] = ()
    step: Annotated[timedelta, Field(gt=timedelta(0))]
    horizon: Annotated[timedelta, Field(gt=timedelta(0))]
    estimation_length: Annotated[timedelta, Field(gt=timedelta(0))]
    estimation_gap: Annotated[timedelta, Field(ge=timedelta(0))] = timedelta(0)
    outcome_delay: Annotated[timedelta, Field(ge=timedelta(0))] = timedelta(0)
    oriented: bool = False
    benchmark: Benchmark = "matched_controls"
    controls: tuple[Text, ...] = ("session", "volatility", "volume")
    min_controls: Annotated[int, Field(ge=1)] = 5
    max_controls: Annotated[int, Field(ge=1)] = 20
    control_stride: Annotated[int, Field(ge=1)] = 12
    cluster_span: Annotated[timedelta, Field(gt=timedelta(0))] = timedelta(hours=6)
    development_end: UTCTimestamp
    embargo: Annotated[timedelta, Field(ge=timedelta(0))]
    holdout_start: UTCTimestamp
    holdout_end: UTCTimestamp
    family: FamilySpec
    alpha: Fraction
    min_effect: Positive
    min_clusters: Annotated[int, Field(ge=5)] = 20
    min_retained_share: Fraction = Decimal("0.5")
    confidence: Fraction
    resamples: Annotated[int, Field(ge=200, le=20000)] = 2000
    block_length: Annotated[int, Field(ge=1)] | None = None
    seed: Annotated[int, Field(ge=0)] = 0
    placebo_offsets: tuple[timedelta, ...] = ()
    min_placebos: Annotated[int, Field(ge=1)] = 20
    sensitivity_horizons: tuple[timedelta, ...] = ()
    claim: Claim = CLAIM

    @model_validator(mode="after")
    def validate_protocol(self) -> Self:
        if tuple(sorted(set(self.universe))) != self.universe:
            raise ValueError("the universe is sorted and unique")
        if self.protocol_id not in self.family.members:
            raise ValueError("the protocol must belong to its declared family")
        for name, span in (
            ("horizon", self.horizon),
            ("estimation_length", self.estimation_length),
            ("estimation_gap", self.estimation_gap),
        ):
            if span % self.step:
                raise ValueError(f"{name} must be a multiple of the step")
        if not self.development_end + self.embargo <= self.holdout_start < self.holdout_end:
            raise ValueError("holdout must start after development plus the embargo")
        if self.max_controls < self.min_controls:
            raise ValueError("max_controls must not be below min_controls")
        if self.alpha >= Decimal("0.5") or self.confidence < Decimal("0.5"):
            raise ValueError("alpha must be below 0.5 and the confidence at least 0.5")
        if self.benchmark == "estimation_mean" and self.outcome_kind == "abs_forward_return":
            raise ValueError("an absolute return has no estimation-mean benchmark")
        if self.benchmark == "matched_controls" and not self.controls:
            raise ValueError("matched controls need at least one control covariate")
        if len(set(self.controls)) != len(self.controls):
            raise ValueError("controls are unique")
        for offset in self.placebo_offsets:
            if offset % self.step or abs(offset) < self.horizon:
                raise ValueError("placebo offsets are step multiples at least one horizon away")
        if len(set(self.placebo_offsets)) != len(self.placebo_offsets):
            raise ValueError("placebo offsets are unique")
        if len(self.placebo_offsets) < self.min_placebos:
            raise ValueError("a protocol declares at least min_placebos placebo offsets")
        if self.min_placebos < -(-1 // self.alpha) - 1:
            raise ValueError("min_placebos is too small for the placebo p-value to reach alpha")
        if not self.sensitivity_horizons:
            raise ValueError("a protocol declares at least one sensitivity horizon")
        if self.oriented and self.outcome_kind != "forward_return":
            raise ValueError("only a forward return has an orientation")
        for horizon in self.sensitivity_horizons:
            if horizon <= timedelta(0) or horizon % self.step or horizon == self.horizon:
                raise ValueError("sensitivity horizons are other positive step multiples")
        return self

    def guard_for(self, horizon: timedelta) -> timedelta:
        """Minimum spacing between events of one series: horizon plus estimation window."""

        return horizon + self.estimation_gap + self.estimation_length

    @property
    def guard(self) -> timedelta:
        return self.guard_for(self.horizon)

    def fingerprint(self) -> str:
        return hashlib.sha256(self.model_dump_json().encode()).hexdigest()


class FrozenProtocol(BaseModel):
    """A protocol with the hash and the moment it was frozen."""

    model_config = _Frozen

    protocol: HypothesisProtocol
    frozen_at: UTCTimestamp
    protocol_hash: Hash

    @model_validator(mode="after")
    def validate_frozen(self) -> Self:
        if self.protocol.fingerprint() != self.protocol_hash:
            raise ValueError("the protocol changed after it was frozen")
        return self


def freeze(protocol: HypothesisProtocol, frozen_at: datetime) -> FrozenProtocol:
    return FrozenProtocol(
        protocol=protocol, frozen_at=frozen_at, protocol_hash=protocol.fingerprint()
    )


class StudyEvent(BaseModel):
    """An exposure episode on one series.

    ``event_time`` is when it happened or was scheduled; ``known_at`` is when it became
    knowable (a detection published later, a calendar read after the fact). The outcome
    window opens at the later of the two, never earlier.
    """

    model_config = _Frozen

    event_id: Text
    key: Text
    event_time: UTCTimestamp
    known_at: UTCTimestamp
    exposure: Text
    reference: Text
    orientation: Literal[-1, 1] = 1
