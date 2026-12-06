"""Versioned composition of strategy decisions (F4.2): selection only, never risk.

A composition pins the registered strategy versions, their maturity, their
parameter fingerprints and the conflict policy, effective from a declared instant:
decisions before it are refused, so a composition cannot be assembled for cutoffs it
was frozen after. ``compose`` accepts exactly one decision per member, so a member
cannot be dropped after its outcome is seen, and selects through the declared policy.
The instant is declared, not proven: a store must keep the spec before its first
use for the guarantee to hold. Agreement is reported with the evidence and the
observation populations the agreeing signals share: signals over one population are
not independent confirmations, and nothing here adds scores, sizes a position or
approves risk (F4.3).
"""

import hashlib
from collections import Counter
from collections.abc import Sequence
from datetime import datetime
from typing import Annotated, Literal

from pydantic import BaseModel, ConfigDict, Field

from quantcore.domain.ohlcv import UTCTimestamp
from quantcore.strategy.conflicts import ConflictPolicy, Resolution, resolve
from quantcore.strategy.contracts import HYPOTHESIS_NOTE, StrategyDecision
from quantcore.strategy.registry import StrategyRegistry

_Frozen = ConfigDict(frozen=True, extra="forbid", strict=True)
_Hash = Annotated[str, Field(min_length=64, max_length=64)]
COMPOSITION_NOTES = (
    "agreement among signals of one observation population is not independent support",
    "composition selects a signal; position size and risk approval belong to the risk engine",
)


class CompositionSpec(BaseModel):
    """Members (``name@version#parameters/maturity``), registry, policy and start."""

    model_config = _Frozen

    version: Literal["1"] = "1"
    effective_from: UTCTimestamp
    registry_fingerprint: _Hash
    members: Annotated[tuple[str, ...], Field(min_length=1)]
    policy: ConflictPolicy

    def fingerprint(self) -> str:
        return hashlib.sha256(self.model_dump_json().encode()).hexdigest()


def _member(name: str, version: str, parameters: str) -> str:
    return f"{name}@{version}#{parameters}"


def _members(registry: StrategyRegistry) -> tuple[str, ...]:
    return tuple(
        f"{_member(s.definition.name, s.definition.version, s.parameters_fingerprint())}"
        f"/{s.definition.maturity}"
        for s in registry.strategies()
    )


def composition_spec(
    registry: StrategyRegistry, effective_from: datetime, policy: ConflictPolicy | None = None
) -> CompositionSpec:
    """Freeze the registry contents and the conflict policy from ``effective_from``."""

    return CompositionSpec(
        effective_from=effective_from,
        registry_fingerprint=registry.fingerprint(),
        members=_members(registry),
        policy=policy or ConflictPolicy(),
    )


class Composition(BaseModel):
    """Selected signal, its agreeing members and what they share."""

    model_config = _Frozen

    spec_fingerprint: _Hash
    resolution: Resolution
    supporting: tuple[str, ...]
    populations: tuple[str, ...]
    shared_evidence: tuple[str, ...]
    notes: tuple[str, ...] = COMPOSITION_NOTES

    @property
    def independent_support(self) -> int:
        """Distinct observation populations behind the agreeing signals."""

        return len(self.populations)


def _population(decision: StrategyDecision) -> str:
    assert decision.bars is not None
    series = decision.bars.series
    return f"{series.venue}|{series.market}|{series.instrument}|{series.source}"


def compose(
    spec: CompositionSpec, registry: StrategyRegistry, decisions: Sequence[StrategyDecision]
) -> Composition:
    """Resolve one complete set of member decisions under the frozen composition."""

    if registry.fingerprint() != spec.registry_fingerprint or _members(registry) != spec.members:
        raise ValueError("the registry differs from the composition it is used with")
    if any(d.as_of < spec.effective_from for d in decisions):
        raise ValueError("decisions precede the composition's effective instant")
    submitted = [
        _member(d.strategy, d.strategy_version, d.parameters_fingerprint) for d in decisions
    ]
    if sorted(submitted) != sorted(item.rpartition("/")[0] for item in spec.members):
        raise ValueError("a composition needs exactly one decision per member")
    resolution = resolve(registry, decisions, spec.policy)
    agreeing = [
        d
        for d in decisions
        if resolution.status == "selected"
        and d.status == "signal"
        and d.direction == resolution.direction
    ]
    shared = Counter(ref.fingerprint for d in agreeing for ref in d.evidence)
    hypothesis = any(HYPOTHESIS_NOTE in d.notes for d in agreeing)
    return Composition(
        spec_fingerprint=spec.fingerprint(),
        resolution=resolution,
        supporting=tuple(sorted(f"{d.strategy}@{d.strategy_version}" for d in agreeing)),
        populations=tuple(sorted({_population(d) for d in agreeing})),
        shared_evidence=tuple(sorted(key for key, count in shared.items() if count > 1)),
        notes=COMPOSITION_NOTES + ((HYPOTHESIS_NOTE,) if hypothesis else ()),
    )
