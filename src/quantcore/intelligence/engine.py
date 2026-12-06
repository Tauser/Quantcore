"""Build evidence from a visible segment with uniform abstention rules."""

from collections.abc import Callable, Mapping
from dataclasses import dataclass, field
from decimal import ROUND_HALF_EVEN, Context, Decimal, localcontext

from pydantic import BaseModel

from quantcore.intelligence.evidence import (
    UNKNOWN,
    EvidenceQuality,
    MarketEvidence,
    Measurement,
    expires,
    parameter_items,
)
from quantcore.intelligence.segment import Segment
from quantcore.quantitative.indicator_types import MissingInput, WarmUp
from quantcore.quantitative.metrics import PRECISION

_CONTEXT = Context(prec=PRECISION, rounding=ROUND_HALF_EVEN)


@dataclass(frozen=True, slots=True)
class Method:
    """Engine identity, its closed state vocabulary and how long evidence stays current."""

    family: str
    name: str
    version: str
    states: frozenset[str]
    validity_bars: int = 2


@dataclass(frozen=True, slots=True)
class Finding:
    """Rule outcome before it is wrapped into published evidence."""

    state: str
    explanation: str
    measurements: Mapping[str, tuple[Decimal, str]]
    strength: Decimal | None = None
    margin: Decimal | None = None
    contradictions: tuple[str, ...] = field(default=())


def _evidence(
    segment: Segment,
    method: Method,
    config: BaseModel,
    quality: EvidenceQuality,
    finding: Finding | None,
    note: str,
) -> MarketEvidence:
    valid = finding is not None
    inputs = (segment.evidence_input(),) if segment.bars else ()
    available = max(item.available_at for item in inputs) if valid else None
    return MarketEvidence(
        family=method.family,
        method=method.name,
        method_version=method.version,
        instrument=segment.series.instrument,
        market=segment.series.market,
        horizon=segment.step,
        as_of=segment.as_of,
        available_at=available,
        valid_until=(
            expires(segment.bars[-1].end_at, segment.step, method.validity_bars) if valid else None
        ),
        inputs=inputs,
        parameters=parameter_items(config),
        quality=quality,
        state=finding.state if finding else UNKNOWN,
        strength=finding.strength if finding else None,
        margin=finding.margin if finding else None,
        measurements=tuple(
            Measurement(name=name, value=value, unit=unit)
            for name, (value, unit) in (finding.measurements.items() if finding else ())
        ),
        contradictions=finding.contradictions if finding else (),
        references=segment.references(),
        explanation=finding.explanation if finding else note,
    )


def classify(
    segment: Segment,
    method: Method,
    config: BaseModel,
    rule: Callable[[Segment], Finding],
) -> MarketEvidence:
    """Run ``rule`` on a valid segment, otherwise abstain with the segment quality."""

    if segment.quality != "valid":
        return _evidence(
            segment, method, config, segment.quality, None, f"abstained: {segment.quality} input"
        )
    with localcontext(_CONTEXT):
        try:
            finding = rule(segment)
        except WarmUp as exc:
            return _evidence(segment, method, config, "warm_up", None, f"abstained: {exc}")
        except MissingInput as exc:
            return _evidence(segment, method, config, "insufficient", None, f"abstained: {exc}")
        except (ValueError, ArithmeticError) as exc:
            return _evidence(segment, method, config, "domain", None, f"abstained: {exc}")
    if finding.state not in method.states:
        raise RuntimeError(f"{method.name} produced an undeclared state: {finding.state}")
    return _evidence(segment, method, config, "valid", finding, "")


def nearest_margin(value: Decimal, thresholds: tuple[Decimal, ...], scale: Decimal) -> Decimal:
    """Distance to the closest decision threshold, divided by the rule scale."""

    return min(abs(value - threshold) for threshold in thresholds) / scale
