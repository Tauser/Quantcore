"""Point-in-time evaluation shared by every strategy.

A strategy sees only what is visible at the cutoff: closed bars available by then,
the latest published evidence of each required method (``as_of`` at or before the
cutoff, same series, same step unless the requirement declares another horizon) and,
optionally, a current Market Fusion assessment and peer series of a declared universe.
Bars closing after the cutoff are a caller error; later evidence and later fusion
assessments are ignored, so they cannot change an earlier decision.
"""

import hashlib
from abc import ABC, abstractmethod
from collections.abc import Mapping
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from decimal import Decimal, localcontext
from typing import Annotated, ClassVar, Literal

from pydantic import BaseModel, ConfigDict, Field, TypeAdapter, ValidationError

from quantcore.domain.ohlcv import ExactDecimal, UTCTimestamp
from quantcore.intelligence.anomaly_flow import ADD_CANCEL, MIRROR, TRANSIENT
from quantcore.intelligence.evidence import (
    EvidenceInput,
    EvidenceQuality,
    MarketEvidence,
    Measurement,
    parameter_items,
)
from quantcore.intelligence.fusion import AssetAssessment
from quantcore.intelligence.segment import Segment, visible_segment
from quantcore.quantitative.contracts import SeriesId
from quantcore.quantitative.indicator_types import IndicatorBar, MissingInput, WarmUp
from quantcore.quantitative.indicator_volatility import average_true_range
from quantcore.strategy.contracts import (
    CONTEXT,
    HYPOTHESIS_NOTE,
    NOTES,
    Direction,
    EvidenceRef,
    FusionRef,
    SimulatedReferences,
    StrategyDecision,
    parameters_hash,
    reference_ratios,
)
from quantcore.strategy.rules import Outcome

_TIMESTAMP = TypeAdapter[datetime](UTCTimestamp)
_EPOCH = datetime(1970, 1, 1, tzinfo=UTC)
type Family = Literal[
    "trend_following",
    "breakout",
    "mean_reversion",
    "momentum",
    "volume_spike",
    "volatility_squeeze",
    "liquidity_sweep",
    "divergence",
    "rotation",
    "multi_timeframe",
]
type Maturity = Literal["reference", "hypothesis"]
# Manipulation hypotheses (F3.4) describe compatibility with spoofing, layering or wash
# trading. No strategy may consume them before a validation exists (prompt 04.2).
MANIPULATION_HYPOTHESES = frozenset({TRANSIENT.name, ADD_CANCEL.name, MIRROR.name})


class StrategyConfig(BaseModel):
    """Parameters shared by the reference strategies (development defaults, not fitted).

    ``stop_atr`` and ``target_atr`` place the simulated references in ATR units from
    the last close; ``validity_bars`` bounds how long a signal stays current and when
    the bar input is stale; ``horizon_bars`` is the declared evaluation horizon.
    """

    model_config = ConfigDict(frozen=True, extra="forbid", strict=True)

    atr_period: Annotated[int, Field(gt=1)] = 14
    stop_atr: Annotated[ExactDecimal, Field(gt=0, le=100)] = Decimal(2)
    target_atr: Annotated[ExactDecimal, Field(gt=0, le=100)] = Decimal(3)
    validity_bars: Annotated[int, Field(gt=0, le=1000)] = 3
    horizon_bars: Annotated[int, Field(gt=0, le=10_000)] = 12

    @property
    def required(self) -> int:
        return self.atr_period + 1


@dataclass(frozen=True, slots=True)
class Requirement:
    """Evidence a strategy consumes: local name, method and accepted method versions.

    ``horizon`` is the evidence horizon when it differs from the series step (a
    multi-timeframe combination is published at its longest horizon).
    ``foreign_inputs`` accepts evidence that also consumed other series of the same
    instrument and market (higher-timeframe aggregates); one input must still be the
    decision series. ``accepts_hypothesis`` is the only way to consume evidence of
    nature ``hypothesis`` and makes the strategy a hypothesis strategy.
    """

    key: str
    method: str
    versions: frozenset[str]
    horizon: timedelta | None = None
    foreign_inputs: bool = False
    accepts_hypothesis: bool = False


@dataclass(frozen=True, slots=True)
class StrategyDefinition:
    """Identity, family, priority (lower wins conflicts) and evidence requirements."""

    name: str
    version: str
    family: Family
    description: str
    priority: int
    requirements: tuple[Requirement, ...]
    applicable_regime: str = "any"
    maturity: Maturity = "reference"

    def __post_init__(self) -> None:
        if not self.name.strip() or not self.version.strip():
            raise ValueError("strategy identity must be named")
        if not self.applicable_regime.strip():
            raise ValueError("a strategy declares its applicable regime")
        self.check(self.requirements)

    def check(self, requirements: tuple[Requirement, ...]) -> None:
        """Guards that also apply to requirements a strategy derives from parameters."""

        keys = [item.key for item in requirements]
        if len(set(keys)) != len(keys):
            raise ValueError("requirement keys must be unique")
        if any(item.method in MANIPULATION_HYPOTHESES for item in requirements):
            raise ValueError("manipulation hypotheses cannot feed a strategy without validation")
        hypothesis = any(item.accepts_hypothesis for item in requirements)
        if hypothesis != (self.maturity == "hypothesis"):
            raise ValueError("hypothesis maturity must match the accepted evidence")


@dataclass(frozen=True, slots=True)
class PeerSeries:
    """Another member of a declared universe and its bars (cross-sectional rules)."""

    series: SeriesId
    bars: tuple[IndicatorBar, ...]


class Abstain(Exception):  # noqa: N818 - a control-flow signal, not an error
    """Raised by a rule to abstain with a declared reason code."""

    def __init__(self, code: str, note: str) -> None:
        super().__init__(note)
        self.code = code


@dataclass(frozen=True, slots=True)
class StrategyContext:
    """Everything a strategy may read for one series at one cutoff."""

    series: SeriesId
    step: timedelta
    as_of: datetime
    bars: tuple[IndicatorBar, ...]
    evidence: tuple[MarketEvidence, ...] = ()
    fusion: AssetAssessment | None = None
    asset: str | None = None
    peers: tuple[PeerSeries, ...] = ()


@dataclass(frozen=True, slots=True)
class RuleInputs:
    """Valid visible bars, the selected evidence, the ATR and the cutoff's peers."""

    segment: Segment
    evidence: Mapping[str, MarketEvidence]
    atr: Decimal
    as_of: datetime | None = None
    peers: tuple[PeerSeries, ...] = ()

    @property
    def close(self) -> Decimal:
        return self.segment.bars[-1].close


@dataclass(frozen=True, slots=True)
class Proposal:
    """Rule outcome: a direction only when every required condition is met."""

    outcome: Outcome
    direction: Direction | None
    score: Decimal | None
    explanation: str
    measurements: Mapping[str, tuple[Decimal, str]] = field(default_factory=dict)
    target: Decimal | None = None
    invalidation: tuple[str, ...] = ()
    peer_inputs: tuple[EvidenceInput, ...] = ()

    def __post_init__(self) -> None:
        if (self.direction is not None) != self.outcome.met:
            raise RuntimeError("a direction is proposed exactly when the conditions are met")


class Strategy(ABC):
    """A pure, deterministic rule set with versioned parameters."""

    definition: ClassVar[StrategyDefinition]
    config_type: ClassVar[type[StrategyConfig]]

    def __init__(self, config: StrategyConfig | None = None) -> None:
        config = config or self.config_type()
        if type(config) is not self.config_type:
            raise TypeError(f"{self.definition.name} expects {self.config_type.__name__}")
        self.config = config
        self.definition.check(self.requirements())

    @property
    def required(self) -> int:
        return self.config.required

    def requirements(self) -> tuple[Requirement, ...]:
        """Evidence requirements; a strategy may derive horizons from its parameters."""

        return self.definition.requirements

    @abstractmethod
    def propose(self, inputs: RuleInputs) -> Proposal:
        """Apply the rule to valid inputs; raise WarmUp/MissingInput/ValueError to abstain."""

    def parameters(self) -> tuple[tuple[str, str], ...]:
        return parameter_items(self.config)

    def parameters_fingerprint(self) -> str:
        return parameters_hash(self.definition.name, self.definition.version, self.parameters())

    def evaluate(self, context: StrategyContext) -> StrategyDecision:
        return evaluate(self, context)


def _evidence_ref(item: MarketEvidence) -> EvidenceRef:
    return EvidenceRef(
        family=item.family,
        method=item.method,
        method_version=item.method_version,
        state=item.state,
        quality=item.quality,
        nature=item.nature,
        as_of=item.as_of,
        available_at=item.available_at,
        valid_until=item.valid_until,
        fingerprint=item.fingerprint(),
    )


def _origin(series: SeriesId) -> tuple[str, str, str, str, str]:
    return series.venue, series.market, series.instrument, series.source, series.unit


def _own_inputs(item: MarketEvidence, series: SeriesId, step: timedelta, foreign: bool) -> bool:
    """Inputs of the decision series; with ``foreign``, also its aggregates.

    Another series qualifies only with the same venue, market, instrument, source and
    unit (another dataset or step of the same origin); one input must be the decision
    series at the decision step.
    """

    if not foreign:
        return all(source.series == series for source in item.inputs)
    own = any(source.series == series and source.step == step for source in item.inputs)
    return own and all(_origin(source.series) == _origin(series) for source in item.inputs)


def _lagged(item: MarketEvidence, series: SeriesId, last_end: datetime) -> bool:
    """True when an input does not end at its latest boundary at or before the last bar."""

    for source in item.inputs:
        if source.series == series:
            if source.window_end != last_end:
                return True
            continue
        boundary = last_end - (last_end - _EPOCH) % source.step
        if source.window_end != boundary:
            return True
    return False


def _select(
    context: StrategyContext, cutoff: datetime, requirement: Requirement
) -> tuple[MarketEvidence | None, str | None]:
    """Latest evidence of the method for this series known at the cutoff, or why not.

    Visibility uses ``known_at`` when the publication carries it (B4 of the F3.6).
    The latest ``as_of`` wins first; only among its publications does the one known
    last win, so a late revision of an older ``as_of`` never displaces a newer cutoff.
    """

    series = context.series
    horizon = requirement.horizon or context.step
    candidates = [
        item
        for item in context.evidence
        if item.method == requirement.method
        and item.instrument == series.instrument
        and item.market == series.market
        and item.horizon == horizon
        and item.visible_at(cutoff)
        and item.inputs
        and _own_inputs(item, series, context.step, requirement.foreign_inputs)
    ]
    method = requirement.method
    if not candidates:
        return None, f"evidence_missing:{method}"
    latest = max(item.as_of for item in candidates)
    current = [item for item in candidates if item.as_of == latest]
    # A revision for the same cutoff known later supersedes the earlier publication;
    # different contents known at the same time remain an unresolved conflict.
    known = max(item.knowledge_time for item in current)
    top = {item.fingerprint(): item for item in current if item.knowledge_time == known}
    if len(top) > 1:
        return None, f"evidence_conflicting_versions:{method}"
    item = next(iter(top.values()))
    if item.method_version not in requirement.versions:
        return item, f"evidence_unsupported_version:{method}/{item.method_version}"
    if item.quality != "valid":
        return item, f"evidence_abstained:{method}/{item.quality}"
    if item.valid_until is None or item.valid_until <= cutoff:
        return item, f"evidence_stale:{method}"
    if item.nature == "hypothesis" and not requirement.accepts_hypothesis:
        return item, f"evidence_unqualified:{method}/hypothesis"
    return item, None


def _fusion(context: StrategyContext, cutoff: datetime) -> AssetAssessment | None:
    """The assessment if it was published by the cutoff and still current."""

    fusion = context.fusion
    if fusion is None or fusion.as_of > cutoff:
        return None
    if fusion.market != context.series.market:
        raise ValueError("fusion assessment belongs to another market")
    if context.asset is None or fusion.asset != context.asset:
        raise ValueError("fusion assessment requires the context asset it was made for")
    if fusion.horizon != context.step:
        raise ValueError("fusion assessment horizon differs from the series step")
    end = fusion.valid_until or fusion.as_of + fusion.horizon
    return fusion if cutoff < end else None


def _fusion_ref(fusion: AssetAssessment) -> FusionRef:
    return FusionRef(
        asset=fusion.asset,
        as_of=fusion.as_of,
        status=fusion.status,
        direction_index=fusion.direction_index,
        abstention=fusion.abstention,
        fingerprint=hashlib.sha256(fusion.model_dump_json().encode()).hexdigest(),
    )


def _fusion_block(fusion: AssetAssessment | None, direction: Direction) -> list[str]:
    """Reason codes when the current fusion assessment does not support the direction.

    Any abstention blocks: a risk limit as ``fusion_risk_block``, every other reason
    (one observation population, material conflict, coverage, versions) as
    ``fusion_abstained:<reason>``. An abstained assessment never acts as a pass.
    """

    if fusion is None:
        return []
    if any(code.startswith("risk_limit:") for code in fusion.abstention):
        return ["fusion_risk_block"]
    if fusion.status == "abstained":
        return [f"fusion_abstained:{code}" for code in fusion.abstention] or [
            "fusion_abstained:unspecified"
        ]
    index = fusion.direction_index
    if index is not None and index and (index > 0) != (direction == "long"):
        return ["fusion_direction_conflict"]
    return []


def _references(
    strategy: Strategy, inputs: RuleInputs, direction: Direction, target: Decimal | None
) -> SimulatedReferences | None:
    config = strategy.config
    entry = inputs.close
    sign = 1 if direction == "long" else -1
    stop = entry - sign * config.stop_atr * inputs.atr
    if target is None:
        target = entry + sign * config.target_atr * inputs.atr
    if stop <= 0 or target <= 0 or (target - entry) * sign <= 0:
        return None
    risk, reward = reference_ratios(entry, stop, target)
    return SimulatedReferences(
        entry=entry, stop=stop, target=target, estimated_risk=risk, reward_to_risk=reward
    )


def evaluate(strategy: Strategy, context: StrategyContext) -> StrategyDecision:
    """Evaluate one strategy at the context cutoff; same inputs give the same decision."""

    cutoff = _TIMESTAMP.validate_python(context.as_of)
    config = strategy.config
    definition = strategy.definition
    segment = visible_segment(
        context.bars,
        context.series,
        context.step,
        cutoff,
        required=strategy.required,
        stale_after=config.validity_bars,
    )
    for peer in context.peers:
        # Caller errors in peer bars (order, cadence, closing after the cutoff) raise.
        visible_segment(peer.bars, peer.series, context.step, cutoff, required=1, stale_after=1)
    selected: dict[str, MarketEvidence] = {}
    refs: list[EvidenceRef] = []
    reasons: list[str] = []
    requirements = strategy.requirements()
    for requirement in requirements:
        item, reason = _select(context, cutoff, requirement)
        if item is not None:
            refs.append(_evidence_ref(item))
        if reason is None and item is not None:
            selected[requirement.key] = item
        else:
            reasons.append(str(reason))
    fusion = _fusion(context, cutoff)
    hypothesis = any(ref.nature == "hypothesis" for ref in refs)
    base: dict[str, object] = {
        "strategy": definition.name,
        "strategy_version": definition.version,
        "parameters": strategy.parameters(),
        "parameters_fingerprint": strategy.parameters_fingerprint(),
        "venue": context.series.venue,
        "market": context.series.market,
        "instrument": context.series.instrument,
        "step": context.step,
        "horizon": context.step * config.horizon_bars,
        "as_of": cutoff,
        "bars": segment.evidence_input() if segment.bars else None,
        "bar_references": segment.references(),
        "evidence": tuple(refs),
        "fusion": _fusion_ref(fusion) if fusion is not None else None,
        "notes": NOTES + ((HYPOTHESIS_NOTE,) if hypothesis else ()),
    }

    def abstain(quality: EvidenceQuality, codes: list[str], note: str) -> StrategyDecision:
        return StrategyDecision.model_validate(
            base
            | {
                "status": "abstained",
                "reason_codes": tuple(dict.fromkeys(codes)),
                "data_quality": quality,
                "explanation": f"abstained: {note}",
            }
        )

    if segment.quality != "valid":
        reasons.insert(0, f"input_{segment.quality}")
        return abstain(segment.quality, reasons, f"{segment.quality} bar input")
    last_end = segment.bars[-1].end_at
    for requirement in requirements:
        item = selected.get(requirement.key)
        if item is not None and _lagged(item, context.series, last_end):
            # Evidence of an earlier bar would be read as if it described the last one.
            del selected[requirement.key]
            reasons.append(f"evidence_stale:{requirement.method}/lagged")
    if reasons:
        return abstain("valid", reasons, "required evidence is not usable at the cutoff")
    with localcontext(CONTEXT):
        try:
            atr = average_true_range(segment.bars, config.atr_period)
            if atr <= 0:
                raise ValueError("average true range is zero")
            inputs = RuleInputs(segment, selected, atr, cutoff, context.peers)
            proposal = strategy.propose(inputs)
        except Abstain as exc:
            return abstain("valid", [exc.code], str(exc))
        except WarmUp as exc:
            return abstain("warm_up", ["input_warm_up"], str(exc))
        except MissingInput as exc:
            return abstain("insufficient", ["input_insufficient"], str(exc))
        except ValidationError:
            raise
        except (ValueError, ArithmeticError) as exc:
            return abstain("domain", ["input_domain"], str(exc))
        measurements = {"atr": (atr, context.series.unit), "close": (inputs.close, "price")}
        measurements |= dict(proposal.measurements)
        available = max(
            [segment.evidence_input().available_at]
            + [item.available_at for item in selected.values() if item.available_at is not None]
            + [item.available_at for item in proposal.peer_inputs]
        )
        result = base | {
            "available_at": available,
            "peer_inputs": proposal.peer_inputs,
            "conditions": proposal.outcome.conditions,
            "measurements": tuple(
                Measurement(name=name, value=value, unit=unit)
                for name, (value, unit) in measurements.items()
            ),
            "data_quality": "valid",
            "explanation": proposal.explanation,
        }
        if proposal.direction is None:
            return StrategyDecision.model_validate(
                result | {"status": "no_signal", "reason_codes": proposal.outcome.reasons}
            )
        references = _references(strategy, inputs, proposal.direction, proposal.target)
    if references is None:
        return abstain("valid", ["invalid_references"], "simulated stop or target not positive")
    blocked = _fusion_block(fusion, proposal.direction)
    if blocked:
        return abstain("valid", blocked, "Market Fusion assessment blocks the direction")
    valid_until = min(
        [segment.bars[-1].end_at + context.step * config.validity_bars]
        + [item.valid_until for item in selected.values() if item.valid_until is not None]
    )
    stop_side = "at_or_below" if proposal.direction == "long" else "at_or_above"
    return StrategyDecision.model_validate(
        result
        | {
            "status": "signal",
            "direction": proposal.direction,
            "score": proposal.score,
            "reason_codes": ("conditions_met",),
            "valid_until": valid_until,
            "references": references,
            "invalidation": (
                f"price_{stop_side}:{references.stop}",
                f"expires_at:{valid_until.isoformat()}",
                *proposal.invalidation,
            ),
        }
    )
