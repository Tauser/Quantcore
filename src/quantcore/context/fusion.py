"""Contextual fusion ``fusion-context/v1``: families of evidence, frozen weights, abstention.

It does **not** replace the Market Fusion of F3.6; it takes that assessment as one family
and adds macro, chain and news families. The output is an ordinal reading (favorable,
neutral, unfavorable, or abstained) with its evidence, contradictions, event risk and
coverage. It is not a probability, a signal or a forecast, and no family direction here is
validated: the sign conventions are declared development choices (``RULES``) and every
verdict carries that note.

Rules of the fusion:

* **Dependence**: each evidence names its ``population`` (what it was measured from);
  one population casts one vote per family, so a republished headline, two views of one
  series or a series and its proxy never count twice.
* **Weights**: per family, declared once and frozen by hash *before* any out-of-sample
  evaluation (``freeze_weights``); ``assess`` refuses weights whose hash or freeze time
  does not hold. Weights are never tuned on the data they are evaluated on.
* **Optional sources**: a family may be absent; the fusion needs at least
  ``MIN_FAMILIES`` covered families, otherwise it abstains with the reasons, and the missing
  families are listed. Rankings are comparable only between assessments that cover the same
  families.
* **Contradiction**: families that point opposite ways with enough strength are reported,
  not averaged away. Event risk comes from scheduled events inside the horizon.
"""

import hashlib
from collections.abc import Mapping, Sequence
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from typing import Annotated, Literal, Self

from pydantic import BaseModel, ConfigDict, Field, model_validator

from quantcore.domain.ohlcv import ExactDecimal, UTCTimestamp

_Frozen = ConfigDict(frozen=True, extra="forbid", strict=True)
VERSION = "fusion-context/v1"
FAMILIES = ("market", "macro", "chain", "news")
MIN_FAMILIES = 2
CONTRADICTION_STRENGTH = Decimal("0.5")
NOTE = (
    "ordinal context from declared, unvalidated sign conventions; not a probability, not a "
    "signal, not a forecast"
)
type Direction = Literal["favorable", "unfavorable", "neutral"]
type Reading = Literal["favorable", "neutral", "unfavorable", "abstained"]


class Evidence(BaseModel):
    """One directional reading from one population, known at a stated instant."""

    model_config = _Frozen

    family: Literal["market", "macro", "chain", "news"]
    name: Annotated[str, Field(min_length=1)]
    population: Annotated[str, Field(min_length=1)]
    direction: Direction
    reference: Annotated[str, Field(min_length=1)]
    known_at: UTCTimestamp
    rule: Annotated[str, Field(min_length=1)]


class Upcoming(BaseModel):
    """A scheduled event inside the horizon (release, halving, unlock)."""

    model_config = _Frozen

    name: Annotated[str, Field(min_length=1)]
    at: UTCTimestamp
    until: UTCTimestamp | None = None  # a date-only event spans its whole UTC day
    kind: Literal["release", "institutional", "chain", "unlock"]
    known_at: UTCTimestamp


class FrozenWeights(BaseModel):
    model_config = _Frozen

    version: str = VERSION
    weights: tuple[tuple[str, ExactDecimal], ...]
    frozen_at: UTCTimestamp
    digest: str

    @model_validator(mode="after")
    def validate_weights(self) -> Self:
        if {f for f, _ in self.weights} != set(FAMILIES):
            raise ValueError("weights are declared for every family")
        if any(w < 0 for _, w in self.weights) or sum(w for _, w in self.weights) != 1:
            raise ValueError("weights are non-negative and sum to one")
        if self.digest != _digest(self.weights, self.frozen_at):
            raise ValueError("the weights were altered after freezing")
        return self


def _digest(weights: Sequence[tuple[str, Decimal]], frozen_at: datetime) -> str:
    stamp = frozen_at.astimezone(UTC).isoformat()
    body = "|".join(f"{f}={w}" for f, w in sorted(weights)) + f"|{VERSION}|{stamp}"
    return hashlib.sha256(body.encode()).hexdigest()


def freeze_weights(weights: Mapping[str, Decimal], frozen_at: datetime) -> FrozenWeights:
    items = tuple(sorted(weights.items()))
    moment = frozen_at.astimezone(UTC)
    return FrozenWeights(weights=items, frozen_at=moment, digest=_digest(items, moment))


DEFAULT_WEIGHTS: Mapping[str, Decimal] = {
    "market": Decimal("0.4"),
    "macro": Decimal("0.3"),
    "news": Decimal("0.2"),
    "chain": Decimal("0.1"),
}


class FamilyReading(BaseModel):
    model_config = _Frozen

    family: str
    favorable: int
    unfavorable: int
    neutral: int
    score: ExactDecimal | None
    populations: int


class ContextAssessment(BaseModel):
    model_config = _Frozen

    version: str = VERSION
    asset: str
    as_of: UTCTimestamp
    horizon: timedelta
    reading: Reading
    score: ExactDecimal | None
    families: tuple[FamilyReading, ...]
    covered: tuple[str, ...]
    directional: tuple[str, ...]
    missing: tuple[str, ...]
    favorable: tuple[str, ...]
    unfavorable: tuple[str, ...]
    contradictions: tuple[str, ...]
    event_risk: Literal["none", "elevated"]
    upcoming: tuple[str, ...]
    abstention: tuple[str, ...]
    weights_digest: str
    comparable_with: tuple[str, ...]
    discarded: tuple[str, ...]
    note: str = NOTE


def _score(counts: tuple[int, int]) -> Decimal | None:
    fav, unf = counts
    return None if fav + unf == 0 else Decimal(fav - unf) / Decimal(fav + unf)


def assess(
    asset: str,
    as_of: datetime,
    horizon: timedelta,
    evidence: Sequence[Evidence],
    upcoming: Sequence[Upcoming],
    frozen: FrozenWeights,
    *,
    evaluation_start: datetime | None = None,
) -> ContextAssessment:
    """Fuse the evidence known at ``as_of``; abstain when coverage is not enough."""

    if evaluation_start is not None and frozen.frozen_at > evaluation_start:
        raise ValueError("the weights were frozen after the evaluation began: not out of sample")
    discarded: list[str] = []
    usable: list[Evidence] = []
    for item in evidence:
        if item.known_at > as_of:
            discarded.append(f"future:{item.name}")
        else:
            usable.append(item)
    weights = dict(frozen.weights)
    readings: list[FamilyReading] = []
    fav_names: list[str] = []
    unf_names: list[str] = []
    for family in FAMILIES:
        grouped: dict[str, list[Evidence]] = {}
        for item in sorted((e for e in usable if e.family == family), key=lambda e: e.name):
            grouped.setdefault(item.population, []).append(item)
        votes: dict[str, Evidence] = {}
        for population, items in grouped.items():
            kept = items[0]
            for extra in items[1:]:
                discarded.append(f"duplicate_population:{extra.name}")
            if len({i.direction for i in items}) > 1:
                # Readings of one population that disagree cancel out: no vote, said aloud.
                kept = kept.model_copy(update={"direction": "neutral"})
                discarded.append(f"conflict_in_population:{population}")
            votes[population] = kept
        fav = [v for v in votes.values() if v.direction == "favorable"]
        unf = [v for v in votes.values() if v.direction == "unfavorable"]
        neutral = len(votes) - len(fav) - len(unf)
        fav_names += [f"{family}:{v.name}" for v in fav]
        unf_names += [f"{family}:{v.name}" for v in unf]
        readings.append(
            FamilyReading(
                family=family,
                favorable=len(fav),
                unfavorable=len(unf),
                neutral=neutral,
                score=_score((len(fav), len(unf))),
                populations=len(votes),
            )
        )
    covered = tuple(r.family for r in readings if r.populations > 0)
    directional = [r for r in readings if r.score is not None and weights[r.family] > 0]
    missing = tuple(f for f in FAMILIES if f not in covered)
    abstention: list[str] = []
    if len(covered) < MIN_FAMILIES:
        abstention.append("insufficient_families")
    if not any(r.score is not None for r in readings):
        abstention.append("no_directional_evidence")
    elif not directional:
        abstention.append("no_weighted_directional_evidence")
    horizon_end = as_of + horizon
    soon = sorted(
        (
            u
            for u in upcoming
            if u.at <= horizon_end and (u.until or u.at) >= as_of and u.known_at <= as_of
        ),
        key=lambda u: (u.at, u.name),
    )
    contradictions = []
    for i, left in enumerate(directional):
        for right in directional[i + 1 :]:
            assert left.score is not None and right.score is not None
            if left.score * right.score < 0 and min(abs(left.score), abs(right.score)) >= (
                CONTRADICTION_STRENGTH
            ):
                contradictions.append(f"{left.family} and {right.family} point opposite ways")
    score: Decimal | None = None
    reading: Reading = "abstained"
    if not abstention:
        total = sum((weights[r.family] for r in directional), Decimal(0))
        score = (
            sum(
                (weights[r.family] * r.score for r in directional if r.score is not None),
                Decimal(0),
            )
            / total
        )
        reading = (
            "favorable"
            if score > Decimal("0.2")
            else "unfavorable"
            if score < Decimal("-0.2")
            else "neutral"
        )
    return ContextAssessment(
        asset=asset,
        as_of=as_of,
        horizon=horizon,
        reading=reading,
        score=score,
        families=tuple(readings),
        covered=covered,
        directional=tuple(r.family for r in directional),
        missing=missing,
        favorable=tuple(fav_names),
        unfavorable=tuple(unf_names),
        contradictions=tuple(contradictions),
        event_risk="elevated" if soon else "none",
        upcoming=tuple(f"{u.name}@{u.at.isoformat()}" for u in soon),
        abstention=tuple(abstention),
        weights_digest=frozen.digest,
        comparable_with=covered,
        discarded=tuple(discarded),
    )


def rank(assessments: Sequence[ContextAssessment]) -> list[tuple[str, int | None, str]]:
    """Rank by score only inside a group that is truly comparable.

    Comparable means the same directional families, the same frozen weights, the same cutoff
    and the same horizon: the score is renormalised over the directional families, so two
    assessments built from different ones measure different things. A group of one has no peer.
    Ties share a rank. The result does not depend on the order of the input.
    """

    groups: dict[tuple[object, ...], list[ContextAssessment]] = {}
    for a in assessments:
        if a.score is not None:
            key = (a.directional, a.weights_digest, a.as_of, a.horizon)
            groups.setdefault(key, []).append(a)
    placed: dict[str, tuple[int | None, str]] = {}
    for members in groups.values():
        if len(members) < 2:
            placed[members[0].asset] = (None, "not_comparable:no_peer_with_same_coverage")
            continue
        ordered = sorted(members, key=lambda a: (-(a.score or 0), a.asset))
        position = 0
        previous: Decimal | None = None
        for index, a in enumerate(ordered, start=1):
            if a.score != previous:
                position = index
                previous = a.score
            placed[a.asset] = (position, "ranked")
    return [(a.asset, *placed.get(a.asset, (None, "abstained"))) for a in assessments]
