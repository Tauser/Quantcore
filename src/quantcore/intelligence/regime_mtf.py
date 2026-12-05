"""Combine per-horizon trend evidence without hiding disagreement or gaps."""

from collections.abc import Sequence
from datetime import datetime
from decimal import Decimal

from pydantic import TypeAdapter

from quantcore.domain.ohlcv import UTCTimestamp
from quantcore.intelligence.evidence import UNKNOWN, MarketEvidence, Measurement
from quantcore.intelligence.regime_trend import TREND

METHOD = "trend-multi-timeframe"
VERSION = "1"
STATES = frozenset({"aligned_up", "aligned_down", "range", "mixed"})
_TIMESTAMP = TypeAdapter[datetime](UTCTimestamp)
_DIRECTION = {"uptrend": 1, "downtrend": -1, "range": 0}


def combine_trends(evidence: Sequence[MarketEvidence], as_of: datetime) -> MarketEvidence:
    """Aligned states require every horizon to be valid, unexpired and in agreement.

    The result is inferred from the component evidence; it adds no new observation,
    so a consumer must not count it together with its own components.
    """

    cutoff = _TIMESTAMP.validate_python(as_of)
    if len(evidence) < 2:
        raise ValueError("multi-timeframe combination needs at least two horizons")
    if any(item.family != TREND.family or item.method != TREND.name for item in evidence):
        raise ValueError("only trend evidence of one method can be combined")
    if len({item.method_version for item in evidence}) != 1:
        raise ValueError("trend evidence of different method versions cannot be combined")
    if len({(item.instrument, item.market) for item in evidence}) != 1:
        raise ValueError("horizons must describe one instrument and market")
    if len({item.horizon for item in evidence}) != len(evidence):
        raise ValueError("each horizon may appear only once")
    if any(item.as_of > cutoff for item in evidence):
        raise ValueError("component evidence is later than the cutoff")
    ordered = sorted(evidence, key=lambda item: item.horizon)
    inputs = tuple(dict.fromkeys(entry for item in ordered for entry in item.inputs))
    references = tuple(dict.fromkeys(ref for item in ordered for ref in item.references))
    labels = [f"{int(item.horizon.total_seconds())}s" for item in ordered]
    usable = [
        item.quality == "valid" and item.valid_until is not None and cutoff < item.valid_until
        for item in ordered
    ]
    common = {
        "family": "multi_timeframe",
        "method": METHOD,
        "method_version": VERSION,
        "instrument": ordered[0].instrument,
        "market": ordered[0].market,
        "horizon": ordered[-1].horizon,
        "as_of": cutoff,
        "inputs": inputs,
        "parameters": (("horizons", ",".join(labels)), ("trend_method", ordered[0].method_version)),
        "references": references,
    }
    if not all(usable):
        missing = [label for label, ok in zip(labels, usable, strict=True) if not ok]
        return MarketEvidence.model_validate(
            {
                **common,
                "available_at": None,
                "valid_until": None,
                "quality": "insufficient",
                "state": UNKNOWN,
                "explanation": f"abstained: horizons without current valid trend {missing}",
            }
        )
    states = [item.state for item in ordered]
    directions = {_DIRECTION.get(state) for state in states}
    contradictions = [
        f"{label}:{name}"
        for label, item in zip(labels, ordered, strict=True)
        for name in item.contradictions
    ]
    if 1 in directions and -1 in directions:
        contradictions.insert(0, "uptrend_vs_downtrend_across_horizons")
    if len(set(states)) == 1 and states[0] in ("uptrend", "downtrend", "range"):
        state = {"uptrend": "aligned_up", "downtrend": "aligned_down"}.get(states[0], "range")
    else:
        state = "mixed"
    strengths = [item.strength for item in ordered if item.strength is not None]
    margins = [item.margin for item in ordered if item.margin is not None]
    return MarketEvidence.model_validate(
        {
            **common,
            "available_at": max(item.available_at for item in ordered if item.available_at),
            "valid_until": min(item.valid_until for item in ordered if item.valid_until),
            "quality": "valid",
            "state": state,
            "strength": min(strengths) if strengths else None,
            "margin": min(margins) if margins else None,
            "measurements": tuple(
                Measurement(
                    name=f"{label}_direction", value=Decimal(_DIRECTION.get(s, 0)), unit="1"
                )
                for label, s in zip(labels, states, strict=True)
            ),
            "contradictions": tuple(dict.fromkeys(contradictions)),
            "explanation": "; ".join(
                f"{label}={s}" for label, s in zip(labels, states, strict=True)
            ),
        }
    )
