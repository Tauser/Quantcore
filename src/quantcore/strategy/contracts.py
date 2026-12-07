"""Versioned decision contract of the Strategy Engine.

A decision is one strategy version evaluated at one cutoff for one series. Its
status is ``signal`` (direction, technical score, simulated references, validity and
invalidation), ``no_signal`` (valid inputs, conditions not met) or ``abstained``
(inputs unusable). Every status carries closed-vocabulary reason codes and the
inputs it consumed. The technical score is a rule-scaled index in [0, 100], never a
probability, and simulated references are not orders: no size or approval exists here.

Version 2 (F4.2) adds the nature of each consumed evidence, the visible windows of the
peer series a cross-sectional rule read, the reason codes of the complementary
catalog and a mandatory note whenever hypothesis evidence was consumed.
"""

import hashlib
import json
from datetime import timedelta
from decimal import ROUND_HALF_EVEN, Context, Decimal, localcontext
from typing import Annotated, Literal, Self

from pydantic import AfterValidator, BaseModel, ConfigDict, Field, model_validator

from quantcore.domain.ohlcv import ExactDecimal, UTCTimestamp
from quantcore.intelligence.evidence import EvidenceInput, EvidenceQuality, Measurement, Nature
from quantcore.quantitative.metrics import PRECISION

CONTRACT_VERSION = "2"
CONTEXT = Context(prec=PRECISION, rounding=ROUND_HALF_EVEN)
_Frozen = ConfigDict(frozen=True, extra="forbid", strict=True)

type Status = Literal["signal", "no_signal", "abstained"]
type Direction = Literal["long", "short"]

SIGNAL_REASONS = frozenset({"conditions_met"})
NO_SIGNAL_REASONS = frozenset(
    {
        "conditions_not_met",
        "regime_mismatch",
        "momentum_opposed",
        "trend_opposed",
        "no_breakout",
        "failed_breakout",
        "breakout_not_fresh",
        "breakout_not_beyond_level",
        "retest_not_accepted",
        "inside_bands",
        "evidence_contradiction",
        "no_event",
        "event_not_fresh",
        "not_confirmed",
        "volatility_not_compressed",
        "higher_timeframe_not_aligned",
        "rank_not_extreme",
        "excess_below_threshold",
    }
)
ABSTENTION_REASONS = frozenset(
    {
        "input_unavailable",
        "input_warm_up",
        "input_gap",
        "input_stale",
        "input_insufficient",
        "input_domain",
        "evidence_missing",
        "evidence_unsupported_version",
        "evidence_stale",
        "evidence_abstained",
        "evidence_conflicting_versions",
        "fusion_risk_block",
        "fusion_abstained",
        "fusion_direction_conflict",
        "invalid_references",
        "evidence_unqualified",
        "universe_insufficient",
        "universe_incomparable",
    }
)
REASON_CODES = SIGNAL_REASONS | NO_SIGNAL_REASONS | ABSTENTION_REASONS
NOTES = (
    "technical score is an ordinal rule index, not a probability or expected return",
    "entry, stop and target are simulated references, not orders",
    "no position size or risk approval is produced by the strategy engine",
    "reference patterns only: no claim of profitability or predictive value",
)
HYPOTHESIS_NOTE = (
    "consumes hypothesis evidence (one operational definition of a structure): "
    "research only, never a fact about intent or a validated rule"
)


def _nonblank(value: str) -> str:
    if not value.strip():
        raise ValueError("strategy text fields must be nonblank")
    return value


def _reason(value: str) -> str:
    base, _, detail = value.partition(":")
    if base not in REASON_CODES or (":" in value and not detail.strip()):
        raise ValueError(f"undeclared reason code: {value}")
    return value


_Text = Annotated[str, AfterValidator(_nonblank)]
ReasonCode = Annotated[str, AfterValidator(_reason)]


def parameters_hash(name: str, version: str, parameters: tuple[tuple[str, str], ...]) -> str:
    """Hash of a strategy identity and its textual parameter list."""

    payload = [name, version, [list(item) for item in parameters]]
    return hashlib.sha256(json.dumps(payload).encode()).hexdigest()


def reason_base(code: str) -> str:
    return code.partition(":")[0]


class Condition(BaseModel):
    """One named rule check; a signal requires every required condition satisfied."""

    model_config = _Frozen

    name: _Text
    satisfied: bool
    required: bool = True
    detail: _Text


class EvidenceRef(BaseModel):
    """The published evidence a decision consumed, identified by its content hash."""

    model_config = _Frozen

    family: _Text
    method: _Text
    method_version: _Text
    state: _Text
    quality: EvidenceQuality
    nature: Nature
    as_of: UTCTimestamp
    available_at: UTCTimestamp | None
    valid_until: UTCTimestamp | None
    fingerprint: Annotated[str, Field(min_length=64, max_length=64)]


class FusionRef(BaseModel):
    """The Market Fusion assessment considered at the cutoff (context, never a signal)."""

    model_config = _Frozen

    asset: _Text
    as_of: UTCTimestamp
    status: _Text
    direction_index: ExactDecimal | None
    abstention: tuple[_Text, ...]
    fingerprint: Annotated[str, Field(min_length=64, max_length=64)]


def reference_ratios(entry: Decimal, stop: Decimal, target: Decimal) -> tuple[Decimal, Decimal]:
    """Stop distance over entry and target distance over stop distance (fixed context)."""

    with localcontext(CONTEXT):
        risk = abs(entry - stop)
        return risk / entry, abs(target - entry) / risk


class SimulatedReferences(BaseModel):
    """Simulated entry/stop/target prices and the stop distance as risk estimate."""

    model_config = _Frozen

    basis: Literal["last_close"] = "last_close"
    entry: ExactDecimal
    stop: ExactDecimal
    target: ExactDecimal
    estimated_risk: ExactDecimal
    reward_to_risk: ExactDecimal

    @model_validator(mode="after")
    def validate_references(self) -> Self:
        if min(self.entry, self.stop, self.target) <= 0:
            raise ValueError("simulated prices must be positive")
        if self.entry == self.stop or self.entry == self.target:
            raise ValueError("stop and target must differ from the entry")
        if (self.stop < self.entry) != (self.target > self.entry):
            raise ValueError("stop and target must lie on opposite sides of the entry")
        expected = reference_ratios(self.entry, self.stop, self.target)
        if (self.estimated_risk, self.reward_to_risk) != expected:
            raise ValueError("risk is stop distance over entry; reward is target over stop")
        return self

    @property
    def direction(self) -> Direction:
        return "long" if self.stop < self.entry else "short"


class StrategyDecision(BaseModel):
    """Point-in-time output of one strategy version for one series."""

    model_config = _Frozen

    contract_version: Literal["2"] = "2"
    strategy: _Text
    strategy_version: _Text
    parameters: tuple[tuple[str, str], ...]
    parameters_fingerprint: Annotated[str, Field(min_length=64, max_length=64)]
    venue: _Text
    market: _Text
    instrument: _Text
    step: Annotated[timedelta, Field(gt=timedelta(0))]
    horizon: Annotated[timedelta, Field(gt=timedelta(0))]
    as_of: UTCTimestamp
    status: Status
    direction: Direction | None = None
    score: ExactDecimal | None = None
    conditions: tuple[Condition, ...] = ()
    reason_codes: Annotated[tuple[ReasonCode, ...], Field(min_length=1)]
    bars: EvidenceInput | None
    bar_references: tuple[_Text, ...] = ()
    peer_inputs: tuple[EvidenceInput, ...] = ()
    evidence: tuple[EvidenceRef, ...] = ()
    fusion: FusionRef | None = None
    available_at: UTCTimestamp | None = None
    valid_until: UTCTimestamp | None = None
    references: SimulatedReferences | None = None
    invalidation: tuple[_Text, ...] = ()
    measurements: tuple[Measurement, ...] = ()
    data_quality: EvidenceQuality
    explanation: _Text
    notes: tuple[str, ...] = NOTES

    @model_validator(mode="after")
    def validate_decision(self) -> Self:
        bases = {reason_base(code) for code in self.reason_codes}
        if len(set(self.reason_codes)) != len(self.reason_codes):
            raise ValueError("reason codes must be unique")
        if self.parameters_fingerprint != parameters_hash(
            self.strategy, self.strategy_version, self.parameters
        ):
            raise ValueError("parameters fingerprint does not match the parameters")
        if self.bars is not None and (
            self.bars.window_end > self.as_of or self.bars.available_at > self.as_of
        ):
            raise ValueError("bar input is not visible at the cutoff")
        if any(
            item.window_end > self.as_of or item.available_at > self.as_of
            for item in self.peer_inputs
        ):
            raise ValueError("peer input is not visible at the cutoff")
        if self.status == "abstained" and self.peer_inputs:
            raise ValueError("an abstention records no peer inputs")
        for item in self.evidence:
            if item.as_of > self.as_of or (
                item.available_at is not None and item.available_at > self.as_of
            ):
                raise ValueError("evidence is not visible at the cutoff")
        if any(item.nature == "hypothesis" for item in self.evidence) != (
            HYPOTHESIS_NOTE in self.notes
        ):
            raise ValueError("the hypothesis note is required exactly when hypothesis is consumed")
        if self.fusion is not None and self.fusion.as_of > self.as_of:
            raise ValueError("fusion assessment is not visible at the cutoff")
        if self.status == "abstained":
            if not bases & ABSTENTION_REASONS or bases & SIGNAL_REASONS:
                raise ValueError("abstention needs abstention reasons")
            if self.data_quality != "valid" and f"input_{self.data_quality}" not in bases:
                raise ValueError("abstention must cite the quality of its bar input")
            self._require_empty()
            return self
        if self.data_quality != "valid" or self.bars is None or self.available_at is None:
            raise ValueError("signal and no_signal require valid, available inputs")
        if not self.available_at <= self.as_of:
            raise ValueError("decision cannot be available after its cutoff")
        latest = max(
            [self.bars.available_at]
            + [item.available_at for item in self.evidence if item.available_at is not None]
            + [item.available_at for item in self.peer_inputs]
        )
        if self.available_at != latest:
            raise ValueError("decision is available when its latest input is")
        if any(item.quality != "valid" for item in self.evidence):
            raise ValueError("signal and no_signal consume only valid evidence")
        if not self.conditions:
            raise ValueError("signal and no_signal must report their conditions")
        if self.status == "no_signal":
            if not bases <= NO_SIGNAL_REASONS:
                raise ValueError("no_signal reasons must come from the no-signal vocabulary")
            if all(item.satisfied for item in self.conditions if item.required):
                raise ValueError("no_signal requires an unmet required condition")
            self._require_empty()
            return self
        if bases != SIGNAL_REASONS:
            raise ValueError("a signal is explained only by its satisfied conditions")
        if not all(item.satisfied for item in self.conditions if item.required):
            raise ValueError("a signal requires every required condition")
        if (
            self.direction is None
            or self.score is None
            or self.references is None
            or self.valid_until is None
            or not self.invalidation
        ):
            raise ValueError("a signal needs direction, score, references and invalidation")
        if not 0 <= self.score <= 100:
            raise ValueError("technical score is an index in [0, 100]")
        if self.references.direction != self.direction:
            raise ValueError("simulated stop and target disagree with the direction")
        if not self.as_of < self.valid_until:
            raise ValueError("a signal must be valid after its cutoff")
        if any(
            item.valid_until is not None and item.valid_until < self.valid_until
            for item in self.evidence
        ):
            raise ValueError("a signal cannot outlive the evidence it consumed")
        return self

    def _require_empty(self) -> None:
        if (
            self.direction is not None
            or self.score is not None
            or self.references is not None
            or self.valid_until is not None
            or self.invalidation
        ):
            raise ValueError("only a signal carries direction, score, references and validity")
        if self.status == "abstained" and self.available_at is not None:
            raise ValueError("an abstention has no availability")

    @property
    def key(self) -> tuple[str, str, str, str, str, timedelta]:
        """Signal cycle key: strategy version, parameter set, series identity."""

        return (
            self.strategy,
            self.strategy_version,
            self.parameters_fingerprint,
            f"{self.venue}|{self.market}",
            self.instrument,
            self.step,
        )

    @property
    def decision_id(self) -> str:
        """Content hash: identical inputs and versions give the identical id."""

        return hashlib.sha256(self.model_dump_json().encode()).hexdigest()

    def measurement(self, name: str) -> Decimal:
        for item in self.measurements:
            if item.name == name:
                return item.value
        raise KeyError(name)
