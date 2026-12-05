"""Observed liquidations and the reserved contracts for external capital flows.

ETF, stablecoin, wallet and exchange-netflow evidence depends on qualified sources
that are not authorized at no cost in this phase. Their contract exists so that
consumers can depend on it, and it always abstains as ``unavailable`` until F8.

Liquidations come from the sampled USD-M force-order stream: the evidence describes
what was observed and never infers unobserved liquidations, positions or a heatmap.
"""

from collections.abc import Callable
from datetime import datetime, timedelta
from decimal import Decimal
from typing import Annotated, Literal

from pydantic import BaseModel, ConfigDict, Field

from quantcore.domain.ohlcv import ExactDecimal
from quantcore.intelligence.engine import Finding, Method, nearest_margin
from quantcore.intelligence.evidence import (
    UNKNOWN,
    EvidenceInput,
    MarketEvidence,
    Measurement,
    parameter_items,
)
from quantcore.intelligence.flow_window import RESEARCH_ONLY_NOTE
from quantcore.quantitative.contracts import SeriesId
from quantcore.quantitative.derivatives_liquidations import ObservedLiquidations
from quantcore.quantitative.indicator_types import MissingInput

type ExternalFlow = Literal["etf_flows", "stablecoin_flows", "wallet_flows", "exchange_netflows"]
EXTERNAL_FLOWS: tuple[ExternalFlow, ...] = (
    "etf_flows",
    "stablecoin_flows",
    "wallet_flows",
    "exchange_netflows",
)

LIQUIDATIONS = Method(
    "liquidations",
    "liquidations-observed",
    "1",
    frozenset({"none_observed", "long_dominant", "short_dominant", "mixed"}),
)
_SAMPLED = "sampled force-order feed: unobserved liquidations are not inferred"


class _NoParameters(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid", strict=True)

    source: Literal["none_authorized"] = "none_authorized"


def external_flow_evidence(
    kind: ExternalFlow, *, instrument: str, as_of: datetime, horizon: timedelta
) -> MarketEvidence:
    """Explicit absence: the contract exists, the source does not (reserved for F8)."""

    if kind not in EXTERNAL_FLOWS:
        raise ValueError(f"unknown external flow: {kind}")
    return MarketEvidence(
        family="external_flow",
        method=f"external-{kind.replace('_', '-')}",
        method_version="0",
        instrument=instrument,
        market="external",
        horizon=horizon,
        as_of=as_of,
        available_at=None,
        valid_until=None,
        inputs=(),
        parameters=parameter_items(_NoParameters()),
        quality="unavailable",
        state=UNKNOWN,
        nature="observed",
        explanation=f"abstained: no qualified source for {kind} is authorized; reserved for F8",
    )


class LiquidationConfig(BaseModel):
    """Side dominance uses executed base quantity of observed force orders."""

    model_config = ConfigDict(frozen=True, extra="forbid", strict=True)

    dominance: Annotated[ExactDecimal, Field(gt=Decimal("0.5"), lt=1)] = Decimal("0.70")


def _liquidation_rule(
    observed: ObservedLiquidations, config: LiquidationConfig
) -> Callable[[], Finding]:
    def rule() -> Finding:
        if not observed.count:
            return Finding(
                state="none_observed",
                explanation=f"no liquidation observed in the window; {_SAMPLED}",
                measurements={"count": (Decimal(0), "count")},
                contradictions=(_SAMPLED,),
            )
        # A SELL force order closes a long position; a BUY closes a short.
        longs = observed.sell_executed_base or Decimal(0)
        shorts = observed.buy_executed_base or Decimal(0)
        total = longs + shorts
        measurements = {
            "count": (Decimal(observed.count), "count"),
            "long_executed_base": (longs, "base"),
            "short_executed_base": (shorts, "base"),
        }
        if not total:
            raise MissingInput(f"{observed.count} orders without executed quantity")
        share = longs / total if longs else Decimal(0)
        measurements["long_share"] = (share, "1")
        if observed.estimated_quote_notional is not None:
            measurements["observed_quote_notional"] = (observed.estimated_quote_notional, "quote")
        if share >= config.dominance:
            state = "long_dominant"
        elif 1 - share >= config.dominance:
            state = "short_dominant"
        else:
            state = "mixed"
        return Finding(
            state=state,
            explanation=(
                f"{observed.count} observed force orders; long share of executed base "
                f"{share:.3f} (dominance {config.dominance}); {_SAMPLED}"
            ),
            measurements=measurements,
            strength=100 * max(share, 1 - share),
            margin=nearest_margin(share, (config.dominance, 1 - config.dominance), Decimal(1)),
            contradictions=(_SAMPLED,),
        )

    return rule


def _abstain(
    observed: ObservedLiquidations, config: LiquidationConfig, quality: str, note: str
) -> MarketEvidence:
    return MarketEvidence(
        family=LIQUIDATIONS.family,
        method=LIQUIDATIONS.name,
        method_version=LIQUIDATIONS.version,
        instrument=observed.instrument,
        market="usd-m-futures",
        horizon=observed.end - observed.start,
        as_of=observed.as_of,
        available_at=None,
        valid_until=None,
        inputs=(),
        parameters=parameter_items(config),
        quality="insufficient" if quality == "insufficient" else "stale",
        state=UNKNOWN,
        nature="observed",
        explanation=f"{note}; {RESEARCH_ONLY_NOTE}",
    )


def classify_liquidations(
    observed: ObservedLiquidations, config: LiquidationConfig | None = None
) -> MarketEvidence:
    """Observed liquidation side dominance over one closed window (research_only)."""

    config = config or LiquidationConfig()
    try:
        finding = _liquidation_rule(observed, config)()
    except MissingInput as exc:
        return _abstain(observed, config, "insufficient", f"abstained: {exc}")
    if finding.state not in LIQUIDATIONS.states:
        raise RuntimeError(f"undeclared liquidation state: {finding.state}")
    step = observed.end - observed.start
    available = max(observed.end, observed.available_at or observed.end)
    if available > observed.as_of:
        raise ValueError("liquidation window is not visible at its cutoff")
    series = SeriesId(
        venue="binance",
        market="usd-m-futures",
        instrument=observed.instrument,
        source="binance-force-orders",
        dataset="liquidation-sampled",
        version="1",
        unit="base",
    )
    valid_until = observed.end + step * LIQUIDATIONS.validity_bars
    current = observed.as_of < valid_until
    return MarketEvidence(
        family=LIQUIDATIONS.family,
        method=LIQUIDATIONS.name,
        method_version=LIQUIDATIONS.version,
        instrument=observed.instrument,
        market="usd-m-futures",
        horizon=step,
        as_of=observed.as_of,
        available_at=available if current else None,
        valid_until=valid_until if current else None,
        inputs=(
            EvidenceInput(
                series=series,
                step=step,
                window_start=observed.start,
                window_end=observed.end,
                available_at=available,
                count=1,
            ),
        ),
        parameters=parameter_items(config),
        quality="valid" if current else "stale",
        state=finding.state if current else UNKNOWN,
        strength=finding.strength if current else None,
        margin=finding.margin if current else None,
        measurements=tuple(
            Measurement(name=name, value=value, unit=unit)
            for name, (value, unit) in finding.measurements.items()
        )
        if current
        else (),
        contradictions=finding.contradictions if current else (),
        nature="observed",
        references=(
            f"liquidations:{observed.instrument}:{observed.start.isoformat()}/"
            f"{observed.end.isoformat()}@{observed.as_of.isoformat()}",
            *observed.references,
        ),
        explanation=(
            f"{finding.explanation if current else 'abstained: stale liquidation window'}; "
            f"{RESEARCH_ONLY_NOTE}"
        ),
    )
