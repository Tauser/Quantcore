"""Structured outputs of the system as citable evidence (F8.4).

Each adapter reads a validated contract object and builds evidence from its fields, never
from free text: numbers come as exact decimal text, the kind follows what the object is (a
rule output on observed data is an inference, a risk decision is an observed system output,
an unconfirmed news claim is a hypothesis). Missing inputs are named in ``Pack.absent`` by
the caller; an adapter never fills one in.
"""

from collections.abc import Sequence
from datetime import datetime

from quantcore.ai.contracts import Evidence, make_evidence
from quantcore.macro.pit import Reading
from quantcore.news.events import NewsEvent
from quantcore.risk.decision import RiskDecision
from quantcore.strategy.contracts import StrategyDecision


def from_strategy(decision: StrategyDecision) -> Evidence:
    name = f"{decision.strategy}@{decision.strategy_version}"
    reasons = ", ".join(decision.reason_codes)
    numbers: tuple[str, ...] = ()
    summary = f"{decision.instrument} status {decision.status}; reason codes {reasons}"
    if decision.status == "signal" and decision.references is not None:
        ref = decision.references
        numbers = (str(ref.entry), str(ref.stop), str(ref.target))
        summary = (
            f"{decision.instrument} simulated {decision.direction} signal; simulated reference "
            f"entry {ref.entry}, stop {ref.stop}, target {ref.target}"
        )
    return make_evidence(
        "inference" if decision.status == "signal" else "observed",
        f"strategy:{name}",
        f"Strategy {name}",
        summary,
        decision.as_of,
        numbers=numbers,
        quality=decision.data_quality,
    )


def from_risk(decision: RiskDecision) -> Evidence:
    reasons = ", ".join(decision.reason_codes)
    numbers: tuple[str, ...] = ()
    summary = f"{decision.instrument} risk outcome {decision.outcome}; reason codes {reasons}"
    if decision.sizing is not None:
        numbers = (str(decision.sizing.approved_quantity), str(decision.sizing.risk_budget))
        summary += (
            f"; approved quantity {decision.sizing.approved_quantity}, "
            f"risk budget {decision.sizing.risk_budget}"
        )
    return make_evidence(
        "observed",
        f"risk:{decision.strategy}",
        f"Risk Engine on {decision.strategy}",
        summary,
        decision.as_of,
        numbers=numbers,
        risks=(f"breaker {decision.breaker_after.status}",),
    )


def from_macro(series_id: str, reading: Reading, as_of: datetime) -> Evidence:
    value = "missing" if reading.value is None else str(reading.value)
    numbers = () if reading.value is None else (value,)
    return make_evidence(
        "observed",
        f"macro:{series_id}",
        f"{series_id} {reading.period.isoformat()}",
        f"value {value} ({reading.kind} release, vintage {reading.vintage.isoformat()})",
        as_of,
        numbers=numbers,
    )


_NEWS_KIND = {
    "primary_statement": "observed",
    "verified_news": "observed",
    "unconfirmed_claim": "hypothesis",
    "interpretation": "inference",
}


def from_news(event: NewsEvent) -> Evidence:
    types = ", ".join(event.event_types) or "unclassified"
    contradictions = ("sources disagree on this item",) if event.disputed else ()
    return make_evidence(
        _NEWS_KIND[event.kind],  # type: ignore[arg-type]
        f"news:{event.event_id}",
        f"News item ({event.kind})",
        f"types {types}; confidence {event.confidence}; "
        f"{event.republications} republications; availability {event.instant.isoformat()}",
        event.instant,
        numbers=(str(event.republications),),
        contradictions=contradictions,
    )


def pack_absences(expected: Sequence[str], present: Sequence[str]) -> tuple[str, ...]:
    """Names expected for a report and not provided, sorted; stated, never filled."""

    return tuple(sorted(set(expected) - set(present)))
