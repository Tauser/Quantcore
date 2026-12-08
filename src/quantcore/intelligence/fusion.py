"""Market Fusion v1 (MI-09): point-in-time combination of published evidence.

A request fixes the cutoff, the universe, the market label, the horizon and the
methodology version. Evidence is assigned to assets by instrument, checked for
visibility, validity, horizon and mapping, deduplicated (republication), reduced to
the latest version known at the cutoff, and grouped by economic factor. Within a
factor, evidence that consumed the same observation population over overlapping time
forms one cluster with one vote, so correlated proxies are not counted twice.

Outputs are ordinal indices in [-100, 100] or [0, 100], never probabilities, and no
assessment is a strategy signal. Abstention records its reasons, and the ranking only
compares eligible assets with the same horizon and comparable coverage.
"""

import hashlib
from collections import defaultdict
from collections.abc import Iterable, Sequence
from datetime import datetime, timedelta
from decimal import ROUND_HALF_EVEN, Context, Decimal, localcontext
from typing import Annotated, Literal, Self

from pydantic import AfterValidator, BaseModel, ConfigDict, Field, model_validator

from quantcore.domain.ohlcv import ExactDecimal, UTCTimestamp
from quantcore.intelligence.evidence import MarketEvidence, overlapping_evidence
from quantcore.intelligence.fusion_rules import (
    DIMENSIONS,
    DIRECTION_FACTORS,
    RISK_ORDER,
    RULE_INDEX,
    RULES_VERSION,
    MethodRule,
    rules_fingerprint,
)
from quantcore.intelligence.market_calendar import ScheduledEvent, latest_versions
from quantcore.quantitative.metrics import PRECISION

_CONTEXT = Context(prec=PRECISION, rounding=ROUND_HALF_EVEN)
_HUNDRED = Decimal(100)
_ONE = Decimal(1)
_ZERO = Decimal(0)
NOTES = (
    "scores are ordinal indices under the declared methodology, not probabilities",
    "an assessment is not a strategy signal and carries no order or size",
    "inputs inherit their research_only limits (ADR 0008, gate 1.6)",
)

type DiscardReason = Literal[
    "outside_universe",
    "outside_markets",
    "stale",
    "horizon_incomparable",
    "unmapped_method",
    "undeclared_state",
    "superseded",
    "revised",
    "conflicting_versions",
]
type Status = Literal["ranked", "not_comparable", "abstained"]
type Level = Literal["unknown", "low", "elevated", "high"]
_Frozen = ConfigDict(frozen=True, extra="forbid", strict=True)


def _nonblank(value: str) -> str:
    if not value.strip():
        raise ValueError("fusion text fields must be nonblank")
    return value


_Text = Annotated[str, AfterValidator(_nonblank)]
_Share = Annotated[ExactDecimal, Field(gt=0, le=1)]


class UniverseMember(BaseModel):
    """One asset and every instrument name its evidence may carry."""

    model_config = _Frozen

    asset: _Text
    instruments: Annotated[tuple[_Text, ...], Field(min_length=1)]


class FusionMethodology(BaseModel):
    """Versioned weights and thresholds; any change requires a new version label."""

    model_config = _Frozen

    version: _Text = "1"
    factor_weights: tuple[tuple[str, ExactDecimal], ...] = tuple(
        (factor, Decimal(1)) for factor in DIRECTION_FACTORS
    )
    max_factor_share: _Share = Decimal("0.5")
    min_direction_factors: Annotated[int, Field(ge=1)] = 2
    min_independent_sources: Annotated[int, Field(ge=1)] = 2
    min_coverage: _Share = Decimal("0.5")
    coverage_tolerance: Annotated[ExactDecimal, Field(ge=0, le=1)] = Decimal("0.25")
    conflict_threshold: _Share = Decimal("0.5")
    horizon_ratio: Annotated[int, Field(ge=1)] = 12
    blocking_risk: Literal["elevated", "high"] = "high"
    event_before: Annotated[timedelta, Field(ge=timedelta(0))] = timedelta(minutes=30)
    event_after: Annotated[timedelta, Field(ge=timedelta(0))] = timedelta(minutes=30)

    @model_validator(mode="after")
    def validate_methodology(self) -> Self:
        names = [name for name, _ in self.factor_weights]
        if sorted(names) != sorted(DIRECTION_FACTORS):
            raise ValueError("weights must name each direction factor exactly once")
        if any(weight <= 0 for _, weight in self.factor_weights):
            raise ValueError("factor weights must be positive")
        if self.min_direction_factors > len(DIRECTION_FACTORS):
            raise ValueError("more direction factors required than exist")
        return self

    def weight(self, factor: str) -> Decimal:
        return dict(self.factor_weights)[factor]


class FusionRequest(BaseModel):
    """Cutoff, universe, market label, horizon and methodology of one fusion run."""

    model_config = _Frozen

    as_of: UTCTimestamp
    market: _Text
    horizon: Annotated[timedelta, Field(gt=timedelta(0))]
    universe: Annotated[tuple[UniverseMember, ...], Field(min_length=1)]
    methodology: FusionMethodology = FusionMethodology()
    events: tuple[ScheduledEvent, ...] = ()
    events_covered_until: UTCTimestamp | None = None
    markets: tuple[_Text, ...] | None = None

    @model_validator(mode="after")
    def validate_request(self) -> Self:
        assets = [member.asset for member in self.universe]
        names = [name for member in self.universe for name in member.instruments]
        if len(set(assets)) != len(assets) or len(set(names)) != len(names):
            raise ValueError("assets and instrument names must be unique in the universe")
        if any("+" in name for name in names):
            raise ValueError("'+' joins instruments in combined evidence; not allowed in names")
        return self


class Discarded(BaseModel):
    model_config = _Frozen

    fingerprint: str
    family: str
    method: str
    instrument: str
    as_of: UTCTimestamp
    reason: DiscardReason


class FactorReading(BaseModel):
    """One factor: ``score`` is None when observed without a directional reading."""

    model_config = _Frozen

    factor: str
    role: Literal["direction", "risk", "context"]
    score: ExactDecimal | None
    clusters: int
    readings: tuple[str, ...]
    evidence: tuple[str, ...]


class RiskReading(BaseModel):
    model_config = _Frozen

    dimension: str
    level: Level
    reasons: tuple[str, ...]


class Scenario(BaseModel):
    """Ordinal support of a direction scenario (shares of factor weight, sum 100)."""

    model_config = _Frozen

    name: Literal["up", "down", "flat"]
    support: ExactDecimal
    factors: tuple[str, ...]


class AssetAssessment(BaseModel):
    model_config = _Frozen

    asset: str
    market: str
    horizon: timedelta
    as_of: UTCTimestamp
    status: Status
    rank: int | None
    direction_index: ExactDecimal | None
    coverage: ExactDecimal
    independent_sources: int
    conflict: ExactDecimal | None
    uncertainty: ExactDecimal
    favorable: tuple[str, ...]
    unfavorable: tuple[str, ...]
    neutral: tuple[str, ...]
    factors: tuple[FactorReading, ...]
    regimes: tuple[str, ...]
    risks: tuple[RiskReading, ...]
    fragility: tuple[str, ...]
    contradictions: tuple[str, ...]
    missing: tuple[str, ...]
    scenarios: tuple[Scenario, ...]
    valid_until: UTCTimestamp | None
    invalidation: tuple[str, ...]
    abstention: tuple[str, ...]
    evidence: tuple[str, ...]
    references: tuple[str, ...]
    discarded: tuple[Discarded, ...]

    def risk(self, dimension: str) -> Level:
        for item in self.risks:
            if item.dimension == dimension:
                return item.level
        raise KeyError(dimension)


class FusionReport(BaseModel):
    model_config = _Frozen

    request: FusionRequest
    rules_version: str
    rules_fingerprint: str
    methodology_fingerprint: str
    assessments: tuple[AssetAssessment, ...]
    ranking: tuple[str, ...]
    unassigned: tuple[Discarded, ...]
    notes: tuple[str, ...] = NOTES

    def fingerprint(self) -> str:
        """Content hash used to verify deterministic replay."""

        return hashlib.sha256(self.model_dump_json().encode()).hexdigest()

    def assessment(self, asset: str) -> AssetAssessment:
        for item in self.assessments:
            if item.asset == asset:
                return item
        raise KeyError(asset)


type _Item = tuple[str, MarketEvidence]


def _label(item: MarketEvidence) -> str:
    return f"{item.method}@{int(item.horizon.total_seconds())}s"


def _discard(fingerprint: str, item: MarketEvidence, reason: DiscardReason) -> Discarded:
    return Discarded(
        fingerprint=fingerprint,
        family=item.family,
        method=item.method,
        instrument=item.instrument,
        as_of=item.as_of,
        reason=reason,
    )


def _identity(item: MarketEvidence) -> tuple[object, ...]:
    return (
        item.family,
        item.method,
        item.method_version,
        item.instrument,
        item.market,
        item.horizon,
        item.parameters,
    )


def _venues(item: MarketEvidence) -> tuple[str, ...]:
    return tuple(sorted({entry.series.venue for entry in item.inputs}))


class _Selection:
    """Evidence of one asset after visibility, mapping, horizon and version checks."""

    def __init__(self, items: Sequence[_Item], request: FusionRequest) -> None:
        self.discarded: list[Discarded] = []
        self.used: list[tuple[str, MarketEvidence, MethodRule]] = []
        self.absent: list[tuple[MarketEvidence, MethodRule]] = []
        self.stale: list[tuple[MarketEvidence, MethodRule]] = []
        self.conflicts: list[str] = []
        cutoff = request.as_of
        ratio = request.methodology.horizon_ratio
        candidates: dict[tuple[object, ...], list[tuple[str, MarketEvidence, MethodRule]]]
        candidates = defaultdict(list)
        for fingerprint, item in items:
            rule = RULE_INDEX.get((item.family, item.method, item.method_version))
            if rule is None:
                self.discarded.append(_discard(fingerprint, item, "unmapped_method"))
                continue
            if rule.role == "absence_contract":
                self.absent.append((item, rule))
                continue
            if (
                not request.horizon <= item.horizon * ratio
                or item.horizon > request.horizon * ratio
            ):
                self.discarded.append(_discard(fingerprint, item, "horizon_incomparable"))
                continue
            candidates[_identity(item)].append((fingerprint, item, rule))
        for group in candidates.values():
            # One method on the same instrument at several venues publishes parallel
            # series. An abstention without inputs names no venue, so it competes
            # with every venue's series (it supersedes them when it is newer).
            venues = sorted({_venues(e[1]) for e in group if e[1].inputs})
            for venue in venues or [()]:
                self._select(
                    [e for e in group if not e[1].inputs or _venues(e[1]) == venue], cutoff
                )
        unique = {(d.fingerprint, d.reason): d for d in self.discarded}
        self.discarded = sorted(
            unique.values(), key=lambda d: (d.reason, d.method, d.as_of, d.fingerprint)
        )
        self.conflicts = sorted(set(self.conflicts))
        self.absent = list({id(e[0]): e for e in self.absent}.values())
        self.stale = list({id(e[0]): e for e in self.stale}.values())

    def _select(
        self, group: Sequence[tuple[str, MarketEvidence, MethodRule]], cutoff: datetime
    ) -> None:
        latest = max(entry[1].as_of for entry in group)
        current = [entry for entry in group if entry[1].as_of == latest]
        for fingerprint, item, _ in group:
            if item.as_of != latest:
                self.discarded.append(_discard(fingerprint, item, "superseded"))
        # A revision of the same cutoff known later replaces the earlier publication.
        known = max(entry[1].knowledge_time for entry in current)
        for fingerprint, item, _ in current:
            if item.knowledge_time != known:
                self.discarded.append(_discard(fingerprint, item, "revised"))
        current = [entry for entry in current if entry[1].knowledge_time == known]
        if len(current) > 1:
            for fingerprint, item, _ in current:
                self.discarded.append(_discard(fingerprint, item, "conflicting_versions"))
            self.conflicts.append(f"conflicting_versions:{_label(current[0][1])}")
            return
        fingerprint, item, rule = current[0]
        if item.quality != "valid":
            self.absent.append((item, rule))
        elif item.valid_until is None or item.valid_until <= cutoff:
            self.discarded.append(_discard(fingerprint, item, "stale"))
            self.stale.append((item, rule))
        elif item.state not in rule.votes and item.state not in rule.risks:
            self.discarded.append(_discard(fingerprint, item, "undeclared_state"))
        else:
            self.used.append((fingerprint, item, rule))


def _mean(values: Sequence[Decimal]) -> Decimal:
    return sum(values, _ZERO) / len(values)


def _clusters(evidence: Sequence[MarketEvidence]) -> list[list[int]]:
    """Connected components of evidence that share an observation population."""

    parent = list(range(len(evidence)))

    def root(index: int) -> int:
        while parent[index] != index:
            parent[index] = parent[parent[index]]
            index = parent[index]
        return index

    for left, right in overlapping_evidence(tuple(evidence)):
        parent[root(right)] = root(left)
    groups: dict[int, list[int]] = defaultdict(list)
    for index in range(len(evidence)):
        groups[root(index)].append(index)
    return sorted(groups.values())


def _factor(
    factor: str, entries: Sequence[tuple[str, MarketEvidence, MethodRule]]
) -> tuple[FactorReading, list[str]]:
    ordered = sorted(entries, key=lambda e: e[0])
    evidence = [entry[1] for entry in ordered]
    clusters = _clusters(evidence)
    contradictions: list[str] = []
    scores: list[Decimal] = []
    signs: set[int] = set()
    for cluster in clusters:
        by_method: dict[tuple[str, str], list[Decimal]] = defaultdict(list)
        for index in cluster:
            vote = ordered[index][2].votes.get(evidence[index].state)
            if vote is not None:
                by_method[(evidence[index].family, evidence[index].method)].append(vote)
                if vote != 0:
                    signs.add(1 if vote > 0 else -1)
        if by_method:
            # Parameter variants of one method count once: their votes are averaged
            # before the cluster averages its methods.
            scores.append(_mean([_mean(votes) for _, votes in sorted(by_method.items())]))
    if len(signs) > 1:
        contradictions.append(f"{factor}:opposite_readings")
    for _, item, rule in ordered:
        if item.state in rule.contradictions:
            contradictions.append(f"{factor}:{rule.contradictions[item.state]}")
        contradictions.extend(f"{_label(item)}:{text}" for text in item.contradictions)
    reading = FactorReading(
        factor=factor,
        role="direction",
        score=_mean(scores) if scores else None,
        clusters=len(clusters),
        readings=tuple(sorted(f"{_label(item)}={item.state}" for item in evidence)),
        evidence=tuple(entry[0] for entry in ordered),
    )
    return reading, contradictions


def _level(levels: Iterable[str]) -> Level:
    found = max(levels, key=lambda name: RISK_ORDER[name], default="unknown")
    if found not in ("unknown", "low", "elevated", "high"):
        raise ValueError(f"unknown risk level: {found}")
    return found  # type: ignore[return-value]


def _events(request: FusionRequest) -> tuple[list[ScheduledEvent], bool]:
    method = request.methodology
    start = request.as_of - method.event_before
    end = request.as_of + request.horizon + method.event_after
    covered = request.events_covered_until is not None and request.events_covered_until >= end
    known = latest_versions(request.events, request.as_of)
    return [e for e in known if start <= e.scheduled_at < end], covered


def _assess(
    member: UniverseMember, items: Sequence[_Item], request: FusionRequest
) -> AssetAssessment:
    method = request.methodology
    selection = _Selection(items, request)
    by_factor: dict[str, list[tuple[str, MarketEvidence, MethodRule]]] = defaultdict(list)
    for entry in selection.used:
        by_factor[entry[2].factor].append(entry)
    contradictions = list(selection.conflicts)
    factors: list[FactorReading] = []
    for factor in DIRECTION_FACTORS:
        if by_factor.get(factor):
            reading, found = _factor(factor, by_factor[factor])
            factors.append(reading)
            contradictions.extend(found)
    direction = {f.factor: f for f in factors}
    voting = {name: f.score for name, f in direction.items() if f.score is not None}
    voters = [
        item
        for _, item, rule in sorted(selection.used, key=lambda e: e[0])
        if rule.role == "direction"
        and rule.factor in voting
        and rule.votes.get(item.state) is not None
    ]
    sources = len(_clusters(voters))
    # Coverage counts factors with a directional reading; a factor observed only in
    # states without direction (transition, mixed, no breakout) is reported missing.
    coverage = Decimal(len(voting)) / len(DIRECTION_FACTORS)

    risk_reasons: dict[str, list[str]] = defaultdict(list)
    risk_levels: dict[str, list[str]] = defaultdict(list)
    fragility: list[str] = []
    regimes: list[str] = []
    context_factors: dict[str, list[tuple[str, MarketEvidence]]] = defaultdict(list)
    for fingerprint, item, rule in sorted(selection.used, key=lambda e: e[0]):
        text = f"{_label(item)}={item.state}"
        if rule.role == "risk" and rule.dimension is not None:
            level = rule.risks[item.state]
            risk_levels[rule.dimension].append(level)
            if level != "low":
                risk_reasons[rule.dimension].append(text)
            if item.state in rule.fragility:
                fragility.append(text)
            if item.state in rule.contradictions:
                contradictions.append(f"{rule.factor}:{rule.contradictions[item.state]}")
            contradictions.extend(f"{_label(item)}:{c}" for c in item.contradictions)
        if rule.role != "direction":
            context_factors[rule.factor].append((fingerprint, item))
        if item.family in ("trend", "multi_timeframe", "volatility", "momentum", "levels"):
            regimes.append(text)

    events, covered = _events(request)
    for event in events:
        risk_levels["event"].append("elevated")
        risk_reasons["event"].append(f"scheduled:{event.event_id}@{event.scheduled_at.isoformat()}")
    if covered:
        risk_levels["event"].append("low")

    missing = [
        f"direction_factor:{name}"
        if name not in direction
        else f"direction_factor:{name}:no_reading"
        for name in DIRECTION_FACTORS
        if name not in voting
    ]
    missing.extend(
        f"{_label(item)}:{item.quality}"
        for item, _ in sorted(selection.absent, key=lambda e: (e[0].method, e[0].horizon))
    )
    missing.extend(
        f"{_label(item)}:stale" for item, _ in sorted(selection.stale, key=lambda e: e[0].method)
    )
    if not covered:
        missing.append("event_calendar:not_covered")

    material = [
        item for item, rule in selection.absent + selection.stale if rule.role != "absence_contract"
    ]
    quality: list[str] = list(risk_levels.get("quality", ()))
    if coverage < method.min_coverage:
        quality.append("high")
        risk_reasons["quality"].append(f"coverage={coverage}")
    elif material or selection.conflicts:
        quality.append("elevated")
        risk_reasons["quality"].append(f"absent_or_stale={len(material)}")
        if selection.conflicts:
            risk_reasons["quality"].append(f"conflicting_versions={len(selection.conflicts)}")
    else:
        quality.append("low")
    risk_levels["quality"] = quality
    risks = tuple(
        RiskReading(
            dimension=dim,
            level=_level(risk_levels.get(dim, ())),
            reasons=tuple(dict.fromkeys(risk_reasons.get(dim, ()))),
        )
        for dim in DIMENSIONS
    )
    missing.extend(f"risk:{r.dimension}" for r in risks if r.level == "unknown")

    with localcontext(_CONTEXT):
        total = sum((method.weight(name) for name in voting), _ZERO)
        positive = sum((method.weight(n) * max(s, _ZERO) for n, s in voting.items()), _ZERO)
        negative = sum((method.weight(n) * max(-s, _ZERO) for n, s in voting.items()), _ZERO)
        index = conflict = None
        scenarios: tuple[Scenario, ...] = ()
        share = _ZERO
        if voting:
            index = _HUNDRED * (positive - negative) / total
            conflict = (
                min(positive, negative) / max(positive, negative) if positive or negative else _ZERO
            )
            share = max(method.weight(name) for name in voting) / total
            scenarios = tuple(
                sorted(
                    (
                        Scenario(
                            name="up",
                            support=_HUNDRED * positive / total,
                            factors=tuple(n for n, s in voting.items() if s > 0),
                        ),
                        Scenario(
                            name="down",
                            support=_HUNDRED * negative / total,
                            factors=tuple(n for n, s in voting.items() if s < 0),
                        ),
                        Scenario(
                            name="flat",
                            support=_HUNDRED - _HUNDRED * (positive + negative) / total,
                            factors=tuple(n for n, s in voting.items() if abs(s) < _ONE),
                        ),
                    ),
                    key=lambda s: (-s.support, s.name),
                )
            )
        uncertainty = _HUNDRED * (_ONE - coverage * (_ONE - (conflict or _ZERO)))

    abstention: list[str] = []
    if len(voting) < method.min_direction_factors or coverage < method.min_coverage:
        abstention.append("insufficient_coverage")
    for _, rule in selection.stale:
        if rule.role == "direction" and rule.factor not in direction:
            abstention.append(f"stale_input:{rule.factor}")
    if not voting:
        abstention.append("no_directional_signal")
    elif share > method.max_factor_share:
        abstention.append("factor_concentration")
    if voting and sources < method.min_independent_sources:
        abstention.append("single_observation_population")
    if conflict is not None and conflict >= method.conflict_threshold:
        abstention.append("material_conflict")
    if selection.conflicts:
        abstention.append("conflicting_versions")
    threshold = RISK_ORDER[method.blocking_risk]
    abstention.extend(
        f"risk_limit:{r.dimension}" for r in risks if RISK_ORDER[r.level] >= threshold
    )
    abstention = list(dict.fromkeys(abstention))

    used = [entry for entry in selection.used]
    valid_until = min((e[1].valid_until for e in used if e[1].valid_until), default=None)
    invalidation = []
    if valid_until is not None:
        invalidation.append(f"inputs_expire_at:{valid_until.isoformat()}")
    invalidation.extend(f"{name}:changes_sign_or_abstains" for name in sorted(voting))
    invalidation.append(f"any_risk_dimension_reaches:{method.blocking_risk}")
    invalidation.extend(f"scheduled_event:{event.event_id}" for event in events)

    for factor, entries in sorted(context_factors.items()):
        role: Literal["risk", "context"] = (
            "risk"
            if any(
                RULE_INDEX[(i.family, i.method, i.method_version)].role == "risk"
                for _, i in entries
            )
            else "context"
        )
        factors.append(
            FactorReading(
                factor=factor,
                role=role,
                score=None,
                clusters=len(_clusters([item for _, item in entries])),
                readings=tuple(sorted(f"{_label(i)}={i.state}" for _, i in entries)),
                evidence=tuple(fp for fp, _ in entries),
            )
        )
    return AssetAssessment(
        asset=member.asset,
        market=request.market,
        horizon=request.horizon,
        as_of=request.as_of,
        status="abstained" if abstention else "ranked",
        rank=None,
        direction_index=index,
        coverage=coverage,
        independent_sources=sources,
        conflict=conflict,
        uncertainty=uncertainty,
        favorable=tuple(sorted(n for n, s in voting.items() if s > 0)),
        unfavorable=tuple(sorted(n for n, s in voting.items() if s < 0)),
        neutral=tuple(sorted(n for n, s in voting.items() if s == 0)),
        factors=tuple(factors),
        regimes=tuple(sorted(regimes)),
        risks=risks,
        fragility=tuple(sorted(fragility)),
        contradictions=tuple(sorted(dict.fromkeys(contradictions))),
        missing=tuple(dict.fromkeys(missing)),
        scenarios=scenarios,
        valid_until=valid_until,
        invalidation=tuple(invalidation),
        abstention=tuple(abstention),
        evidence=tuple(sorted(e[0] for e in used)),
        references=tuple(sorted({ref for e in used for ref in e[1].references})),
        discarded=tuple(selection.discarded),
    )


def _rank_key(item: AssetAssessment) -> tuple[object, ...]:
    elevated = sum(1 for r in item.risks if RISK_ORDER[r.level] >= RISK_ORDER["elevated"])
    return (-abs(item.direction_index or _ZERO), elevated, item.uncertainty, item.asset)


def fuse(request: FusionRequest, evidence: Iterable[MarketEvidence]) -> FusionReport:
    """Fuse evidence for every asset of the universe at the request cutoff.

    The result depends only on the request and the evidence with ``as_of`` at or before
    the cutoff: input order, exact republication (same fingerprint) and recomputations
    with a later ``as_of`` are not even recorded, so they cannot change the report.
    Arithmetic runs in a fixed Decimal context, independent of the caller's.

    Evidence is visible when its ``as_of`` and its ``known_at`` are at or before the
    cutoff, so a re-issue known after the cutoff cannot change the report, and among
    publications for the same cutoff the one known last wins (earlier ones are
    ``revised``). A revision for an older ``as_of`` never displaces a publication for a
    later ``as_of``, however late it became known. Publications without ``known_at``
    are assumed known at ``as_of``;
    for those the store must be append-only by ``as_of`` (a same-identity re-issue
    surfaces as ``conflicting_versions``; a new parameter set or method version would
    be read as extra evidence). ``markets`` (optional) restricts
    the markets whose evidence is read; ``None`` reads every market of the universe.
    """

    owner = {name: m.asset for m in request.universe for name in m.instruments}
    grouped: dict[str, list[_Item]] = defaultdict(list)
    unassigned: list[Discarded] = []
    visible: dict[str, MarketEvidence] = {}
    for published in evidence:
        if published.visible_at(request.as_of):
            fingerprint = published.fingerprint()
            kept = visible.get(fingerprint)
            # Same content republished: keep the latest knowledge time, so a revision
            # reverted later (A, B, A) resolves to A, as in the Strategy Engine.
            if kept is None or published.knowledge_time > kept.knowledge_time:
                visible[fingerprint] = published
    for pair in sorted(visible.items()):
        assets = {owner.get(name) for name in pair[1].instrument.split("+")}
        if len(assets) != 1 or None in assets:
            unassigned.append(_discard(pair[0], pair[1], "outside_universe"))
            continue
        if request.markets is not None and not set(pair[1].market.split("+")) <= set(
            request.markets
        ):
            unassigned.append(_discard(pair[0], pair[1], "outside_markets"))
            continue
        grouped[assets.pop() or ""].append(pair)
    with localcontext(_CONTEXT):
        return _report(request, grouped, unassigned)


def _report(
    request: FusionRequest, grouped: dict[str, list[_Item]], unassigned: list[Discarded]
) -> FusionReport:
    assessed = [_assess(m, grouped.get(m.asset, []), request) for m in request.universe]
    eligible = [a for a in assessed if a.status == "ranked"]
    reference = max((a.coverage for a in eligible), default=_ZERO)
    tolerance = request.methodology.coverage_tolerance
    comparable = [a for a in eligible if reference - a.coverage <= tolerance]
    order = sorted(comparable, key=_rank_key)
    rank = {a.asset: position for position, a in enumerate(order, start=1)}
    final = []
    for item in assessed:
        if item.status == "ranked" and item.asset not in rank:
            item = item.model_copy(
                update={
                    "status": "not_comparable",
                    "abstention": (f"coverage_not_comparable:{item.coverage}<{reference}",),
                }
            )
        elif item.asset in rank:
            item = item.model_copy(update={"rank": rank[item.asset]})
        final.append(item)
    return FusionReport(
        request=request,
        rules_version=RULES_VERSION,
        rules_fingerprint=rules_fingerprint(),
        methodology_fingerprint=hashlib.sha256(
            request.methodology.model_dump_json().encode()
        ).hexdigest(),
        assessments=tuple(final),
        ranking=tuple(a.asset for a in order),
        unassigned=tuple(unassigned),
    )
