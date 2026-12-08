"""Versioned evidence contract shared by the market intelligence engines.

Evidence is descriptive. ``strength`` and ``margin`` are rule-scaled indices, never
probabilities, and a state other than ``unknown`` requires a valid quality.

``known_at`` is when the publication itself became known (written to a store or emitted
by a replay). It is not part of the content fingerprint: the same content published
twice is one evidence. Without it the publication is assumed known at ``as_of``, which
is only point-in-time correct for stores that are append-only by ``as_of``.
"""

import hashlib
from datetime import datetime, timedelta
from typing import Annotated, Literal, Self

from pydantic import AfterValidator, BaseModel, ConfigDict, Field, model_validator

from quantcore.domain.ohlcv import ExactDecimal, UTCTimestamp
from quantcore.quantitative.contracts import SeriesId

Nature = Literal["observed", "estimated", "inferred", "hypothesis"]
EvidenceQuality = Literal[
    "valid", "warm_up", "insufficient", "gap", "stale", "unavailable", "domain"
]
UNKNOWN = "unknown"


def _nonblank(value: str) -> str:
    if not value.strip():
        raise ValueError("evidence text fields must be nonblank")
    return value


_Text = Annotated[str, AfterValidator(_nonblank)]


class EvidenceInput(BaseModel):
    """One input series and the visible interval the evidence consumed."""

    model_config = ConfigDict(frozen=True, extra="forbid", strict=True)

    series: SeriesId
    step: Annotated[timedelta, Field(gt=timedelta(0))]
    window_start: UTCTimestamp
    window_end: UTCTimestamp
    available_at: UTCTimestamp
    count: Annotated[int, Field(gt=0)]

    @model_validator(mode="after")
    def validate_input(self) -> Self:
        if not self.window_start < self.window_end <= self.available_at:
            raise ValueError("input window must close before it is available")
        if self.window_end - self.window_start != self.step * self.count:
            raise ValueError("input count must cover the contiguous window")
        return self


class Measurement(BaseModel):
    """A named quantity that explains the classification."""

    model_config = ConfigDict(frozen=True, extra="forbid", strict=True)

    name: _Text
    value: ExactDecimal
    unit: _Text


class MarketEvidence(BaseModel):
    """Point-in-time classification published by one engine method version."""

    model_config = ConfigDict(frozen=True, extra="forbid", strict=True)

    family: _Text
    method: _Text
    method_version: _Text
    instrument: _Text
    market: _Text
    horizon: Annotated[timedelta, Field(gt=timedelta(0))]
    as_of: UTCTimestamp
    available_at: UTCTimestamp | None
    valid_until: UTCTimestamp | None
    inputs: tuple[EvidenceInput, ...]
    parameters: tuple[tuple[str, str], ...]
    quality: EvidenceQuality
    state: _Text
    strength: ExactDecimal | None = None
    margin: ExactDecimal | None = None
    measurements: tuple[Measurement, ...] = ()
    contradictions: tuple[_Text, ...] = ()
    nature: Nature = "inferred"
    references: tuple[_Text, ...] = ()
    explanation: _Text
    known_at: UTCTimestamp | None = None

    @model_validator(mode="after")
    def validate_evidence(self) -> Self:
        if self.known_at is not None and self.known_at < self.as_of:
            raise ValueError("evidence cannot be known before its cutoff")
        if any(
            item.window_end > self.as_of or item.available_at > self.as_of for item in self.inputs
        ):
            raise ValueError("evidence input is not visible at the cutoff")
        if self.quality == "valid":
            if self.state == UNKNOWN:
                raise ValueError("valid evidence must name a state")
            if (
                not self.inputs
                or not self.references
                or self.available_at is None
                or self.valid_until is None
            ):
                raise ValueError("valid evidence requires inputs, references and validity")
            if not max(item.available_at for item in self.inputs) <= self.available_at:
                raise ValueError("evidence cannot be available before its inputs")
            if not self.available_at <= self.as_of < self.valid_until:
                raise ValueError("evidence must be available and unexpired at the cutoff")
        elif (
            self.state != UNKNOWN
            or self.strength is not None
            or self.margin is not None
            or self.available_at is not None
            or self.valid_until is not None
        ):
            raise ValueError("abstaining evidence must be unknown without strength or validity")
        if self.strength is not None and not 0 <= self.strength <= 100:
            raise ValueError("strength is an index in [0, 100]")
        if self.margin is not None and self.margin < 0:
            raise ValueError("threshold margin cannot be negative")
        if len(set(self.contradictions)) != len(self.contradictions):
            raise ValueError("contradictions must be unique")
        return self

    def fingerprint(self) -> str:
        """Content hash used to verify deterministic replay; ``known_at`` is excluded."""

        return hashlib.sha256(self.model_dump_json(exclude={"known_at"}).encode()).hexdigest()

    @property
    def knowledge_time(self) -> datetime:
        """When this publication is known: ``known_at``, or ``as_of`` for legacy stores."""

        return self.known_at if self.known_at is not None else self.as_of

    def visible_at(self, cutoff: datetime) -> bool:
        """Published for a cutoff not after ``cutoff`` and already known by then."""

        return self.as_of <= cutoff and self.knowledge_time <= cutoff

    def measurement(self, name: str) -> ExactDecimal:
        for item in self.measurements:
            if item.name == name:
                return item.value
        raise KeyError(name)


def parameter_items(parameters: object) -> tuple[tuple[str, str], ...]:
    """Stable textual parameter list from a frozen configuration model."""

    if not isinstance(parameters, BaseModel):
        raise TypeError("parameters must be a configuration model")
    return tuple(sorted((key, str(value)) for key, value in parameters.model_dump().items()))


def expires(window_end: datetime, step: timedelta, bars: int) -> datetime:
    """Evidence stays current until ``bars`` further intervals could have closed."""

    return window_end + step * bars


def overlapping_evidence(
    evidence: tuple[MarketEvidence, ...],
) -> tuple[tuple[int, int], ...]:
    """Index pairs that consumed the same observation population over overlapping time.

    Series match on venue, market, instrument and source, so trades and aggregate
    trades of one instrument (one execution population) overlap. A fusion step must
    not count such pairs as independent evidence.
    """

    def key(item: EvidenceInput) -> tuple[str, str, str, str]:
        series = item.series
        return series.venue, series.market, series.instrument, series.source

    pairs = []
    for left in range(len(evidence)):
        for right in range(left + 1, len(evidence)):
            if any(
                key(a) == key(b) and a.window_start < b.window_end and b.window_start < a.window_end
                for a in evidence[left].inputs
                for b in evidence[right].inputs
            ):
                pairs.append((left, right))
    return tuple(pairs)
