"""Initial catalog: Trend Following, Breakout, Mean Reversion and Momentum (v1).

Each strategy is a reference pattern with explicit rules and versioned development
defaults chosen before any evaluation. None is fitted to outcomes and none carries a
claim of profitability; the F5 backtests decide whether any of them has value.
"""

from collections.abc import Sequence
from datetime import datetime, timedelta
from decimal import Decimal
from typing import Annotated, ClassVar, Self

from pydantic import Field, model_validator

from quantcore.domain.ohlcv import ExactDecimal
from quantcore.intelligence.evidence import MarketEvidence
from quantcore.intelligence.regime_levels import BREAKOUT, LevelsConfig, classify_breakout
from quantcore.intelligence.regime_trend import (
    MOMENTUM,
    TREND,
    MomentumConfig,
    TrendConfig,
    classify_momentum,
    classify_trend,
)
from quantcore.quantitative.contracts import SeriesId
from quantcore.quantitative.indicator_types import IndicatorBar
from quantcore.quantitative.indicator_volatility import compute as volatility
from quantcore.strategy.contracts import Direction
from quantcore.strategy.engine import (
    Proposal,
    Requirement,
    RuleInputs,
    Strategy,
    StrategyConfig,
    StrategyDefinition,
)
from quantcore.strategy.rules import Check, all_of

_HUNDRED = Decimal(100)
_TREND = Requirement("trend", TREND.name, frozenset({TREND.version}))
_MOMENTUM = Requirement("momentum", MOMENTUM.name, frozenset({MOMENTUM.version}))
_BREAKOUT = Requirement("breakout", BREAKOUT.name, frozenset({BREAKOUT.version}))
_SIDES: dict[str, Direction] = {"uptrend": "long", "downtrend": "short"}
_MOMENTUM_SIDES: dict[str, Direction] = {"positive": "long", "negative": "short"}


def _clip(value: Decimal) -> Decimal:
    return max(Decimal(0), min(_HUNDRED, value))


def _strength(item: MarketEvidence) -> Decimal:
    return item.strength if item.strength is not None else Decimal(0)


def _no_contradictions(item: MarketEvidence, key: str) -> Check:
    return Check(
        f"{key}_without_contradictions",
        not item.contradictions,
        f"{key} contradictions: {list(item.contradictions) or 'none'}",
        "evidence_contradiction",
    )


def _dependent(
    side: Direction | None, name: str, satisfied: bool, detail: str, reason: str
) -> Check:
    """A check that only applies once a direction exists; otherwise not evaluated."""

    if side is None:
        return Check(name, False, f"not evaluated without a direction ({detail})", reason, False)
    return Check(name, satisfied, detail, reason)


class TrendFollowingConfig(StrategyConfig):
    """No extra parameters: direction comes from the published trend evidence."""


class TrendFollowing(Strategy):
    """Follow a directional trend regime unless momentum points the other way.

    Long when trend evidence is ``uptrend`` and momentum is not ``negative``; short
    in mirror. Score: mean of the trend strength (ADX) and momentum strength indices.
    """

    definition = StrategyDefinition(
        name="trend-following",
        version="1",
        family="trend_following",
        description="trend regime direction, momentum not opposed, ATR references",
        priority=20,
        requirements=(_TREND, _MOMENTUM),
    )
    config_type: ClassVar[type[StrategyConfig]] = TrendFollowingConfig

    def propose(self, inputs: RuleInputs) -> Proposal:
        trend, momentum = inputs.evidence["trend"], inputs.evidence["momentum"]
        side = _SIDES.get(trend.state)
        opposite = {"long": "negative", "short": "positive"}.get(side or "")
        outcome = all_of(
            Check(
                "trend_directional",
                side is not None,
                f"trend state {trend.state}",
                "regime_mismatch",
            ),
            _no_contradictions(trend, "trend"),
            _dependent(
                side,
                "momentum_not_opposed",
                momentum.state != opposite,
                f"momentum state {momentum.state}",
                "momentum_opposed",
            ),
        )
        agrees = side is not None and _MOMENTUM_SIDES.get(momentum.state) == side
        score = (_strength(trend) + (_strength(momentum) if agrees else Decimal(0))) / 2
        return Proposal(
            outcome=outcome,
            direction=side if outcome.met else None,
            score=_clip(score) if outcome.met else None,
            explanation=f"trend {trend.state}, momentum {momentum.state}",
            measurements={"trend_strength": (_strength(trend), "index")},
            invalidation=(f"evidence_state_change:{TREND.name}",),
        )


class MomentumStrategyConfig(StrategyConfig):
    """No extra parameters: direction comes from the published momentum evidence."""


class MomentumStrategy(Strategy):
    """Follow a momentum reading unless the trend regime points the other way.

    Long when momentum is ``positive`` and the trend is not ``downtrend``; short in
    mirror. Score: momentum strength index (twice the RSI distance from 50).
    """

    definition = StrategyDefinition(
        name="momentum",
        version="1",
        family="momentum",
        description="momentum direction, trend not opposed, ATR references",
        priority=40,
        requirements=(_MOMENTUM, _TREND),
    )
    config_type: ClassVar[type[StrategyConfig]] = MomentumStrategyConfig

    def propose(self, inputs: RuleInputs) -> Proposal:
        momentum, trend = inputs.evidence["momentum"], inputs.evidence["trend"]
        side = _MOMENTUM_SIDES.get(momentum.state)
        opposite = {"long": "downtrend", "short": "uptrend"}.get(side or "")
        outcome = all_of(
            Check(
                "momentum_directional",
                side is not None,
                f"momentum state {momentum.state}",
                "regime_mismatch",
            ),
            _no_contradictions(momentum, "momentum"),
            _dependent(
                side,
                "trend_not_opposed",
                trend.state != opposite,
                f"trend state {trend.state}",
                "trend_opposed",
            ),
        )
        return Proposal(
            outcome=outcome,
            direction=side if outcome.met else None,
            score=_clip(_strength(momentum)) if outcome.met else None,
            explanation=f"momentum {momentum.state}, trend {trend.state}",
            invalidation=(f"evidence_state_change:{MOMENTUM.name}",),
        )


class BreakoutConfig(StrategyConfig):
    """Freshness of the breakout event and whether a retest still qualifies."""

    max_event_age: Annotated[int, Field(ge=0, le=1000)] = 1
    accept_retest: bool = False


class Breakout(Strategy):
    """Enter in the direction of a fresh confirmed-pivot breakout.

    Long on ``breakout_up`` (or ``retest_up`` when accepted) at most ``max_event_age``
    bars old, without simultaneous up and down breakouts; short in mirror. Score:
    distance from the broken level in ATR units, times 100, capped at 100.
    """

    definition = StrategyDefinition(
        name="breakout",
        version="1",
        family="breakout",
        description="fresh breakout of the latest confirmed pivot level, ATR references",
        priority=10,
        requirements=(_BREAKOUT,),
    )
    config_type: ClassVar[type[StrategyConfig]] = BreakoutConfig

    def propose(self, inputs: RuleInputs) -> Proposal:
        config = self.config
        assert isinstance(config, BreakoutConfig)
        evidence = inputs.evidence["breakout"]
        phase, _, side_name = evidence.state.rpartition("_")
        phases = {"breakout", "retest"} if config.accept_retest else {"breakout"}
        active = phase in phases and side_name in ("up", "down")
        side: Direction | None = None
        measurements: dict[str, tuple[Decimal, str]] = {}
        fresh = False
        if active:
            side = "long" if side_name == "up" else "short"
            age = evidence.measurement(f"{side_name}_event_age")
            level = evidence.measurement(f"{side_name}_level")
            fresh = age <= config.max_event_age
            sign = 1 if side == "long" else -1
            extension = sign * (inputs.close - level) / inputs.atr
            measurements = {"event_age": (age, "bars"), "extension_atr": (extension, "atr")}
        if evidence.state.startswith("failed_"):
            reason = "failed_breakout"
        elif phase == "retest":
            reason = "retest_not_accepted"
        else:
            reason = "no_breakout"
        outcome = all_of(
            Check("breakout_active", active, f"breakout state {evidence.state}", reason),
            _no_contradictions(evidence, "breakout"),
            _dependent(
                side,
                "breakout_fresh",
                fresh,
                f"event age {measurements['event_age'][0] if active else 'n/a'} "
                f"<= {config.max_event_age}",
                "breakout_not_fresh",
            ),
            _dependent(
                side,
                "close_beyond_level",
                bool(measurements) and measurements["extension_atr"][0] > 0,
                f"extension {measurements['extension_atr'][0] if active else 'n/a'} ATR",
                "breakout_not_beyond_level",
            ),
        )
        score = _clip(_HUNDRED * measurements["extension_atr"][0]) if outcome.met else None
        return Proposal(
            outcome=outcome,
            direction=side if outcome.met else None,
            score=score,
            explanation=f"breakout state {evidence.state}",
            measurements=measurements,
            invalidation=(f"evidence_state_change:{BREAKOUT.name}",),
        )


class MeanReversionConfig(StrategyConfig):
    """Bollinger %B extremes inside a range regime; the target is the middle band."""

    band_period: Annotated[int, Field(gt=1)] = 20
    band_multiplier: Annotated[ExactDecimal, Field(gt=0, le=10)] = Decimal(2)
    lower_percent_b: ExactDecimal = Decimal(0)
    upper_percent_b: ExactDecimal = Decimal(1)

    @model_validator(mode="after")
    def validate_band(self) -> Self:
        if not self.lower_percent_b < Decimal("0.5") < self.upper_percent_b:
            raise ValueError("percent B thresholds must satisfy lower < 0.5 < upper")
        return self

    @property
    def required(self) -> int:
        return max(self.atr_period + 1, self.band_period)


class MeanReversion(Strategy):
    """Fade a close outside the Bollinger bands while the trend regime is ``range``.

    Long when %B <= ``lower_percent_b``, short when %B >= ``upper_percent_b``. The
    simulated target is the middle band. Score: 100 x |%B - 0.5|, capped at 100.
    """

    definition = StrategyDefinition(
        name="mean-reversion",
        version="1",
        family="mean_reversion",
        description="Bollinger %B extreme in a range regime, middle-band target",
        priority=30,
        requirements=(_TREND,),
    )
    config_type: ClassVar[type[StrategyConfig]] = MeanReversionConfig

    def propose(self, inputs: RuleInputs) -> Proposal:
        config = self.config
        assert isinstance(config, MeanReversionConfig)
        trend = inputs.evidence["trend"]
        bars = inputs.segment.bars
        parameters: dict[str, int | Decimal] = {
            "period": config.band_period,
            "multiplier": config.band_multiplier,
        }
        percent_b = volatility("bollinger_percent_b", bars, parameters)["value"]
        middle = volatility("bollinger_bands", bars, parameters)["middle"]
        side: Direction | None = None
        if percent_b <= config.lower_percent_b:
            side = "long"
        elif percent_b >= config.upper_percent_b:
            side = "short"
        outcome = all_of(
            Check(
                "range_regime",
                trend.state == "range",
                f"trend state {trend.state}",
                "regime_mismatch",
            ),
            Check(
                "outside_bands",
                side is not None,
                f"%B {percent_b} vs {config.lower_percent_b}/{config.upper_percent_b}",
                "inside_bands",
            ),
        )
        return Proposal(
            outcome=outcome,
            direction=side if outcome.met else None,
            score=_clip(_HUNDRED * abs(percent_b - Decimal("0.5"))) if outcome.met else None,
            explanation=f"trend {trend.state}, %B {percent_b:.4f}",
            measurements={"percent_b": (percent_b, "1"), "middle_band": (middle, "price")},
            target=middle if outcome.met else None,
            invalidation=(f"evidence_state_change:{TREND.name}",),
        )


CATALOG: tuple[type[Strategy], ...] = (TrendFollowing, Breakout, MeanReversion, MomentumStrategy)


def standard_evidence(
    bars: Sequence[IndicatorBar],
    series: SeriesId,
    step: timedelta,
    as_of: datetime,
    *,
    trend: TrendConfig | None = None,
    momentum: MomentumConfig | None = None,
    levels: LevelsConfig | None = None,
) -> tuple[MarketEvidence, ...]:
    """Publish the F3.1 evidence the catalog consumes, from bars visible at ``as_of``."""

    return (
        classify_trend(bars, series, step, as_of, trend),
        classify_momentum(bars, series, step, as_of, momentum),
        classify_breakout(bars, series, step, as_of, levels),
    )
