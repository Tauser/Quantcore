"""Fragility, squeeze and cascade patterns, and the reserved expiry contract (F3.3).

These methods combine aligned derivative grids into descriptive patterns. A
squeeze or cascade is reported only as *compatible* with the observed price, open
interest, funding and (when the force-order feed covered the window) liquidations:
open interest and funding never identify who closed positions or why, so the
evidence is a ``hypothesis`` with explicit confirmation and invalidation criteria.

Dated futures and options expiries need a qualified instrument source that is not
collected yet; their contract abstains as ``unavailable`` and is never mixed with
perpetual data.
"""

from collections.abc import Callable
from datetime import datetime, timedelta
from decimal import Decimal
from typing import Annotated, Literal, Self, cast

from pydantic import BaseModel, ConfigDict, Field, model_validator

from quantcore.domain.ohlcv import ExactDecimal
from quantcore.intelligence.derivatives_positioning import (
    FAMILY,
    ExtremeConfig,
    FundingConfig,
    latest_rank,
)
from quantcore.intelligence.derivatives_window import LiquidationWindow, MetricWindow, align
from quantcore.intelligence.engine import Finding, Method
from quantcore.intelligence.evidence import UNKNOWN, MarketEvidence, parameter_items
from quantcore.intelligence.flow_window import Window, classify_windows
from quantcore.quantitative.indicator_types import MissingInput, WarmUp

FRAGILITY = Method(
    FAMILY,
    "positioning-fragility",
    "1",
    frozenset({"long_side_fragile", "short_side_fragile", "mixed_stretch", "not_fragile"}),
)
SQUEEZE = Method(
    FAMILY,
    "squeeze-cascade-pattern",
    "1",
    frozenset(
        {
            "long_squeeze_compatible",
            "short_squeeze_compatible",
            "long_cascade_compatible",
            "short_cascade_compatible",
            "deleveraging_without_crowding",
            "pattern_invalidated",
            "no_pattern",
        }
    ),
)

_FRAGILITY_NOTE = "fragility describes crowded, costly positioning; it does not predict a squeeze"
_PATTERN_NOTE = (
    "compatible pattern only: open interest and funding do not prove forced closing or its cause"
)
_UNCOVERED = "liquidation feed not covered: a cascade cannot be confirmed"
_SAMPLED = (
    "force-order feed is a sampled snapshot (at most one order per second and symbol): "
    "unobserved liquidations are not inferred"
)


class _Config(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid", strict=True)


def _pct(values: tuple[Decimal, ...], lag: int) -> Decimal:
    if len(values) <= lag:
        raise WarmUp(f"{len(values)} points, change over {lag} needs {lag + 1}")
    if values[-1 - lag] <= 0:
        raise ValueError("relative change needs a positive base")
    return 100 * (values[-1] - values[-1 - lag]) / values[-1 - lag]


def _aligned(windows: tuple[MetricWindow, ...]) -> None:
    if len({window.points[-1].at for window in windows}) != 1:
        raise ValueError("derivative grids are not aligned")


class FragilityConfig(_Config):
    """Open interest high in its own history plus same-side crowding conditions.

    Long-side conditions: funding at or above ``funding.elevated_high``; top-trader
    positions at least ``crowded`` long; price and open interest both rising over
    ``lookback``. Short-side conditions mirror them with funding below
    ``funding.shorts_pay_below`` and price falling while open interest rises.
    """

    lookback: Annotated[int, Field(gt=0)] = 12
    price_pct: Annotated[ExactDecimal, Field(gt=0)] = Decimal("0.3")
    oi_pct: Annotated[ExactDecimal, Field(gt=0)] = Decimal("0.5")
    oi_rank: ExtremeConfig = ExtremeConfig()
    oi_high_rank: Annotated[ExactDecimal, Field(gt=Decimal("0.5"), lt=1)] = Decimal("0.80")
    funding: FundingConfig = FundingConfig()
    crowded: Annotated[ExactDecimal, Field(gt=Decimal("0.5"), lt=1)] = Decimal("0.60")
    min_conditions: Annotated[int, Field(gt=0, le=3)] = 2

    @model_validator(mode="after")
    def validate_rank(self) -> Self:
        if self.oi_rank.transform != "level":
            raise ValueError("fragility ranks the open interest level")
        return self


def _fragility_rule(config: FragilityConfig) -> Callable[[tuple[MetricWindow, ...]], Finding]:
    def rule(windows: tuple[MetricWindow, ...]) -> Finding:
        _aligned(windows)
        close, oi, funding, *rest = windows
        oi_rank, history = latest_rank(oi.values, config.oi_rank)
        price_change = _pct(close.values, config.lookback)
        oi_change = _pct(oi.values, config.lookback)
        rate = funding.values[-1]
        building = oi_change >= config.oi_pct
        long_conditions = {
            "funding_elevated": rate >= config.funding.elevated_high,
            "price_and_oi_rising": building and price_change >= config.price_pct,
        }
        short_conditions = {
            "funding_negative": rate < config.funding.shorts_pay_below,
            "price_falling_oi_rising": building and price_change <= -config.price_pct,
        }
        measurements: dict[str, tuple[Decimal, str]] = {
            "oi_rank": (oi_rank, "1"),
            "oi_history": (Decimal(history), "count"),
            "price_change_pct": (price_change, "%"),
            "oi_change_pct": (oi_change, "%"),
            "funding_rate": (rate, "rate per funding interval"),
        }
        if rest:
            top_long = rest[0].values[-1]
            long_conditions["top_positions_crowded_long"] = top_long >= config.crowded
            short_conditions["top_positions_crowded_short"] = top_long <= 1 - config.crowded
            measurements["top_positions_long"] = (top_long, "1")
        longs = [name for name, met in long_conditions.items() if met]
        shorts = [name for name, met in short_conditions.items() if met]
        oi_high = oi_rank >= config.oi_high_rank
        if oi_high and len(longs) >= config.min_conditions and not shorts:
            state = "long_side_fragile"
        elif oi_high and len(shorts) >= config.min_conditions and not longs:
            state = "short_side_fragile"
        elif oi_high and longs and shorts:
            state = "mixed_stretch"
        else:
            state = "not_fragile"
        measurements["long_conditions"] = (Decimal(len(longs)), "count")
        measurements["short_conditions"] = (Decimal(len(shorts)), "count")
        total = len(long_conditions)
        return Finding(
            state=state,
            explanation=(
                f"open interest rank {oi_rank:.3f} (high at {config.oi_high_rank}); long-side "
                f"conditions {', '.join(longs) or 'none'}; short-side "
                f"{', '.join(shorts) or 'none'} of {total} each ({state}); {_FRAGILITY_NOTE}"
            ),
            measurements=measurements,
            strength=Decimal(100 * max(len(longs), len(shorts))) / total,
            margin=abs(oi_rank - config.oi_high_rank),
            contradictions=(_FRAGILITY_NOTE,)
            + (("long and short conditions coexist",) if longs and shorts else ()),
        )

    return rule


def classify_fragility(
    close: MetricWindow,
    open_interest: MetricWindow,
    funding: MetricWindow,
    top_positions: MetricWindow | None = None,
    config: FragilityConfig | None = None,
) -> MarketEvidence:
    """Descriptive fragility of one side from aligned grids (inferred)."""

    config = config or FragilityConfig()
    if top_positions is None and config.min_conditions > 2:
        raise ValueError("without top positions at most two conditions per side exist")
    expected = ("close", "open_interest", "funding")
    windows = (close, open_interest, funding) + ((top_positions,) if top_positions else ())
    for window, name in zip(windows, (*expected, "long_top_positions"), strict=False):
        if not window.metric.startswith(name):
            raise ValueError(f"expected a {name} window, got {window.metric}")
    return classify_windows(
        align(windows), FRAGILITY, config, _fragility_rule(config), nature="inferred"
    )


class SqueezeConfig(_Config):
    """Thresholds over ``lookback`` steps; funding is the value in force at its start.

    A squeeze needs a price move, an open interest drop and prior crowding of the
    squeezed side in funding. A cascade further needs larger moves and same-side
    liquidations observed in ``cascade_buckets`` covered buckets with ``dominance``
    of the observed executed base.
    """

    lookback: Annotated[int, Field(gt=0)] = 6
    move_pct: Annotated[ExactDecimal, Field(gt=0)] = Decimal("0.5")
    oi_drop_pct: Annotated[ExactDecimal, Field(gt=0)] = Decimal("0.5")
    cascade_move_pct: Annotated[ExactDecimal, Field(gt=0)] = Decimal("1.0")
    cascade_oi_drop_pct: Annotated[ExactDecimal, Field(gt=0)] = Decimal("1.0")
    long_crowded_funding: ExactDecimal = Decimal("0.0001")
    short_crowded_funding: ExactDecimal = Decimal(0)
    cascade_buckets: Annotated[int, Field(gt=0)] = 2
    dominance: Annotated[ExactDecimal, Field(gt=Decimal("0.5"), lt=1)] = Decimal("0.70")

    @model_validator(mode="after")
    def validate_thresholds(self) -> Self:
        if (
            self.cascade_move_pct < self.move_pct
            or self.cascade_oi_drop_pct < self.oi_drop_pct
            or self.cascade_buckets > self.lookback
            or self.short_crowded_funding > self.long_crowded_funding
        ):
            raise ValueError("cascade thresholds must not be looser than squeeze thresholds")
        return self


def _liquidation_leg(
    window: LiquidationWindow, last: datetime, side: str, config: SqueezeConfig
) -> tuple[Decimal | None, int, int]:
    """Share of same-side executed base, buckets with it and observed orders."""

    buckets = window.buckets[-config.lookback :]
    if (
        window.buckets[-1].end_at != last
        or len(buckets) < config.lookback
        or buckets[0].open_at != last - window.step * config.lookback
    ):
        raise MissingInput("covered liquidation buckets do not span the lookback")
    buckets = window.buckets[-config.lookback :]
    same = sum((b.long_base if side == "long" else b.short_base for b in buckets), Decimal(0))
    total = sum((b.long_base + b.short_base for b in buckets), Decimal(0))
    with_side = sum(1 for b in buckets if (b.long_base if side == "long" else b.short_base) > 0)
    return (same / total if total else None), with_side, sum(b.count for b in buckets)


def _squeeze_rule(config: SqueezeConfig) -> Callable[[tuple[Window, ...]], Finding]:
    def rule(windows: tuple[Window, ...]) -> Finding:
        close, oi, funding = cast(tuple[MetricWindow, MetricWindow, MetricWindow], windows[:3])
        _aligned((close, oi, funding))
        liquidations = cast(LiquidationWindow, windows[3]) if len(windows) > 3 else None
        price_change = _pct(close.values, config.lookback)
        oi_change = _pct(oi.values, config.lookback)
        if len(funding.values) <= config.lookback:
            raise WarmUp("funding in force at the lookback start is not in the window")
        prior_funding = funding.values[-1 - config.lookback]
        measurements: dict[str, tuple[Decimal, str]] = {
            "price_change_pct": (price_change, "%"),
            "oi_change_pct": (oi_change, "%"),
            "prior_funding": (prior_funding, "rate per funding interval"),
            "lookback": (Decimal(config.lookback), "steps"),
        }
        contradictions = [_PATTERN_NOTE]
        moved = abs(price_change) >= config.move_pct
        deleveraged = oi_change <= -config.oi_drop_pct
        side = "short" if price_change > 0 else "long"
        crowded = (
            prior_funding < config.short_crowded_funding
            if side == "short"
            else prior_funding >= config.long_crowded_funding
        )
        legs = [moved, deleveraged, crowded]
        share: Decimal | None = None
        with_side = 0
        leg = None
        if liquidations is not None:
            try:
                leg = _liquidation_leg(liquidations, close.points[-1].at, side, config)
            except MissingInput:
                leg = None
        if leg is None:
            contradictions.append(_UNCOVERED)
        else:
            share, with_side, orders = leg
            contradictions.append(_SAMPLED)
            measurements["covered_buckets"] = (Decimal(config.lookback), "count")
            measurements["liquidation_orders"] = (Decimal(orders), "count")
            measurements["same_side_buckets"] = (Decimal(with_side), "count")
            if share is not None:
                measurements["same_side_share"] = (share, "1")
                if share <= 1 - config.dominance:
                    contradictions.append("observed liquidations are dominated by the other side")
            legs.append(share is not None and share >= config.dominance)
        cascade = (
            moved
            and deleveraged
            and abs(price_change) >= config.cascade_move_pct
            and oi_change <= -config.cascade_oi_drop_pct
            and share is not None
            and share >= config.dominance
            and with_side >= config.cascade_buckets
        )
        invalidated = share is not None and share <= 1 - config.dominance
        if not (moved and deleveraged):
            state = "no_pattern"
            if moved and oi_change > 0:
                contradictions.append("open interest rose during the move (invalidates a squeeze)")
        elif invalidated:
            state = "pattern_invalidated"
        elif cascade:
            state = f"{side}_cascade_compatible"
        elif crowded:
            state = f"{side}_squeeze_compatible"
        else:
            state = "deleveraging_without_crowding"
        measurements["legs_confirmed"] = (Decimal(sum(legs)), "count")
        measurements["legs_total"] = (Decimal(len(legs)), "count")
        return Finding(
            state=state,
            explanation=(
                f"over {config.lookback} steps close {price_change:+.3f}%, open interest "
                f"{oi_change:+.3f}%, funding at start {prior_funding}; {sum(legs)} of "
                f"{len(legs)} legs ({state}). Confirmation: price move, OI drop, prior "
                f"crowding of the {side} side and same-side observed liquidations. "
                "Invalidation: OI rising during the move or liquidations dominated by the "
                f"other side. {_PATTERN_NOTE}"
            ),
            measurements=measurements,
            strength=Decimal(100 * sum(legs)) / len(legs),
            margin=min(
                abs(abs(price_change) - config.move_pct) / config.move_pct,
                abs(oi_change + config.oi_drop_pct) / config.oi_drop_pct,
            ),
            contradictions=tuple(dict.fromkeys(contradictions)),
        )

    return rule


def classify_squeeze(
    close: MetricWindow,
    open_interest: MetricWindow,
    funding: MetricWindow,
    liquidations: LiquidationWindow | None = None,
    config: SqueezeConfig | None = None,
) -> MarketEvidence:
    """Squeeze or cascade *compatible* pattern (hypothesis, never causal proof)."""

    config = config or SqueezeConfig()
    for window, name in ((close, "close"), (open_interest, "open_interest"), (funding, "funding")):
        if not window.metric.startswith(name):
            raise ValueError(f"expected a {name} window, got {window.metric}")
    windows: tuple[Window, ...] = align((close, open_interest, funding))
    if liquidations is not None:
        windows += (liquidations,)
    return classify_windows(windows, SQUEEZE, config, _squeeze_rule(config), nature="hypothesis")


type ExpiryKind = Literal["dated_futures", "options"]
EXPIRY_KINDS: tuple[ExpiryKind, ...] = ("dated_futures", "options")


class _ExpirySource(_Config):
    source: Literal["none_qualified"] = "none_qualified"


def expiry_evidence(
    kind: ExpiryKind, *, instrument: str, as_of: datetime, horizon: timedelta
) -> MarketEvidence:
    """Explicit absence: expiries need a qualified dated instrument source.

    Binance delivery contracts and Deribit, OKX or Bybit options are planned
    sources (see the F3.3 checkpoint); perpetual data never stands in for them.
    """

    if kind not in EXPIRY_KINDS:
        raise ValueError(f"unknown expiry kind: {kind}")
    return MarketEvidence(
        family="derivatives_expiry",
        method=f"expiry-{kind.replace('_', '-')}",
        method_version="0",
        instrument=instrument,
        market="external",
        horizon=horizon,
        as_of=as_of,
        available_at=None,
        valid_until=None,
        inputs=(),
        parameters=parameter_items(_ExpirySource()),
        quality="unavailable",
        state=UNKNOWN,
        nature="observed",
        explanation=(
            f"abstained: no qualified {kind.replace('_', ' ')} source or instrument is "
            "collected; perpetual data is not a substitute"
        ),
    )
