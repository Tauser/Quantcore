"""Complementary catalog (F4.2): six candidates over eligible published features.

Each strategy declares its observable event, threshold, confirmation, invalidation,
expiry and applicable regime, and draws its score from a single evidence so that
correlated conditions act as filters, never as additive votes. Development defaults
were fixed before any evaluation; none is fitted and none carries a claim of value.

``liquidity-sweep@1`` consumes the stop-hunt candidate, which is ``hypothesis``
evidence (one SMC/ICT definition of price structure). It is a hypothesis strategy,
kept out of the reference registry, and its decisions carry the hypothesis note.
Manipulation hypotheses (spoofing, layering, wash trading) feed no strategy.
"""

from collections.abc import Sequence
from datetime import datetime, timedelta
from decimal import Decimal
from typing import Annotated, ClassVar, Self

from pydantic import Field, model_validator

from quantcore.domain.ohlcv import ExactDecimal
from quantcore.intelligence.anomaly_candles import (
    SPIKE,
    STOP_HUNT,
    SpikeConfig,
    StopHuntConfig,
    classify_spike,
    classify_stop_hunt,
)
from quantcore.intelligence.evidence import EvidenceInput, MarketEvidence
from quantcore.intelligence.regime_levels import (
    BREAKOUT,
    DIVERGENCE,
    LevelsConfig,
    classify_divergence,
    confirmed_pivots,
)
from quantcore.intelligence.regime_mtf import METHOD as MTF_METHOD
from quantcore.intelligence.regime_mtf import VERSION as MTF_VERSION
from quantcore.intelligence.regime_mtf import combine_trends
from quantcore.intelligence.regime_trend import MOMENTUM, TREND, TrendConfig, classify_trend
from quantcore.intelligence.regime_volatility import (
    VOLATILITY,
    VolatilityConfig,
    classify_volatility,
)
from quantcore.intelligence.segment import visible_segment
from quantcore.quantitative.contracts import SeriesId
from quantcore.quantitative.indicator_types import IndicatorBar, MissingInput
from quantcore.strategy.catalog import _clip, _dependent, _no_contradictions, _strength
from quantcore.strategy.contracts import Direction
from quantcore.strategy.engine import (
    Abstain,
    Proposal,
    Requirement,
    RuleInputs,
    Strategy,
    StrategyConfig,
    StrategyDefinition,
)
from quantcore.strategy.rules import Check, all_of

_HUNDRED = Decimal(100)
_HALF = Decimal("0.5")
_TREND = Requirement("trend", TREND.name, frozenset({TREND.version}))
_MOMENTUM = Requirement("momentum", MOMENTUM.name, frozenset({MOMENTUM.version}))
_BREAKOUT = Requirement("breakout", BREAKOUT.name, frozenset({BREAKOUT.version}))
_VOLATILITY = Requirement("volatility", VOLATILITY.name, frozenset({VOLATILITY.version}))
_SPIKE = Requirement("spike", SPIKE.name, frozenset({SPIKE.version}))
_DIVERGENCE = Requirement("divergence", DIVERGENCE.name, frozenset({DIVERGENCE.version}))
_STOP_HUNT = Requirement(
    "stop_hunt", STOP_HUNT.name, frozenset({STOP_HUNT.version}), accepts_hypothesis=True
)
_OPPOSED_TREND = {"long": "downtrend", "short": "uptrend"}
_MOMENTUM_SIDE = {"long": "positive", "short": "negative"}


def _conflicts(item: MarketEvidence) -> tuple[str, ...]:
    """Contradictions proper: declared alternatives and notes are not conflicts."""

    return tuple(
        text
        for text in item.contradictions
        if not text.startswith("alternative:") and not text.startswith("SMC/ICT")
    )


def _trend_not_opposed(trend: MarketEvidence, side: Direction | None) -> Check:
    return _dependent(
        side,
        "trend_not_opposed",
        side is not None and trend.state != _OPPOSED_TREND[side],
        f"trend state {trend.state}",
        "trend_opposed",
    )


def _close_location(bar: IndicatorBar) -> Decimal:
    span = bar.high - bar.low
    return (bar.close - bar.low) / span if span else _HALF


# --- Volume Spike ---------------------------------------------------------------------


class VolumeSpikeConfig(StrategyConfig):
    """Close location of the spike bar that confirms the move (share of its range)."""

    min_close_location: Annotated[ExactDecimal, Field(gt=Decimal("0.5"), le=1)] = Decimal("0.6")


class VolumeSpike(Strategy):
    """Follow a joint price and volume spike that closes in its direction.

    Event: ``price_volume_spike_up``/``_down`` on the last bar (robust z of return and
    volume, thresholds of the evidence). Confirmation: the bar closes in the upper
    (lower) part of its range. Regime: the trend is not opposed. Score: spike strength.
    Price-only and volume-only spikes are ``no_event``: one side alone is not the event.
    """

    definition = StrategyDefinition(
        name="volume-spike",
        version="1",
        family="volume_spike",
        description="joint price/volume spike continuation, trend not opposed",
        priority=45,
        requirements=(_SPIKE, _TREND),
        applicable_regime="any trend state except one opposed to the spike",
    )
    config_type: ClassVar[type[StrategyConfig]] = VolumeSpikeConfig

    def propose(self, inputs: RuleInputs) -> Proposal:
        config = self.config
        assert isinstance(config, VolumeSpikeConfig)
        spike, trend = inputs.evidence["spike"], inputs.evidence["trend"]
        side: Direction | None = {
            "price_volume_spike_up": "long",
            "price_volume_spike_down": "short",
        }.get(spike.state)  # type: ignore[assignment]
        location = _close_location(inputs.segment.bars[-1])
        confirmed = (
            location >= config.min_close_location
            if side == "long"
            else location <= 1 - config.min_close_location
        )
        outcome = all_of(
            Check("joint_spike", side is not None, f"spike state {spike.state}", "no_event"),
            Check(
                "spike_without_conflicts",
                not _conflicts(spike),
                f"conflicts: {list(_conflicts(spike)) or 'none'}",
                "evidence_contradiction",
            ),
            _dependent(
                side,
                "close_location_confirms",
                confirmed,
                f"close location {location:.3f} vs {config.min_close_location}",
                "not_confirmed",
            ),
            _trend_not_opposed(trend, side),
        )
        return Proposal(
            outcome=outcome,
            direction=side if outcome.met else None,
            score=_clip(_strength(spike)) if outcome.met else None,
            explanation=(
                f"spike {spike.state}, trend {trend.state}; "
                f"{len(spike.contradictions)} alternatives declared by the evidence"
            ),
            measurements={"close_location": (location, "1")},
            invalidation=(f"evidence_state_change:{SPIKE.name}",),
        )


# --- Volatility Squeeze ---------------------------------------------------------------


class VolatilitySqueezeConfig(StrategyConfig):
    """Compression rank before the release and freshness of the breakout."""

    max_compressed_rank: Annotated[ExactDecimal, Field(gt=0, lt=1)] = Decimal("0.20")
    max_event_age: Annotated[int, Field(ge=0, le=1000)] = 1


class VolatilitySqueeze(Strategy):
    """Enter a fresh breakout that releases a volatility compression.

    Event: ``breakout_up``/``_down`` of a confirmed pivot at most ``max_event_age``
    bars old, close beyond the level. Regime: ATR% rank ``transition_lag`` bars earlier
    (``previous_rank`` of the volatility evidence) at or below ``max_compressed_rank``.
    Score: compression depth, 100 x (1 - previous rank). It shares the breakout
    evidence with ``breakout@1``; agreement between both is not independent support.
    """

    definition = StrategyDefinition(
        name="volatility-squeeze",
        version="1",
        family="volatility_squeeze",
        description="fresh pivot breakout after low ATR% rank, ATR references",
        priority=15,
        requirements=(_VOLATILITY, _BREAKOUT),
        applicable_regime="low volatility (compressed ATR% rank) turning into a breakout",
    )
    config_type: ClassVar[type[StrategyConfig]] = VolatilitySqueezeConfig

    def propose(self, inputs: RuleInputs) -> Proposal:
        config = self.config
        assert isinstance(config, VolatilitySqueezeConfig)
        volatility, breakout = inputs.evidence["volatility"], inputs.evidence["breakout"]
        previous = volatility.measurement("previous_rank")
        phase, _, name = breakout.state.rpartition("_")
        active = phase == "breakout" and name in ("up", "down")
        side: Direction | None = None
        age = extension = Decimal(0)
        if active:
            side = "long" if name == "up" else "short"
            age = breakout.measurement(f"{name}_event_age")
            level = breakout.measurement(f"{name}_level")
            extension = (1 if side == "long" else -1) * (inputs.close - level) / inputs.atr
        reason = "failed_breakout" if breakout.state.startswith("failed_") else "no_breakout"
        outcome = all_of(
            Check(
                "compressed_before",
                previous <= config.max_compressed_rank,
                f"previous ATR% rank {previous} <= {config.max_compressed_rank}",
                "volatility_not_compressed",
            ),
            Check("breakout_active", active, f"breakout state {breakout.state}", reason),
            _no_contradictions(breakout, "breakout"),
            _dependent(
                side,
                "breakout_fresh",
                age <= config.max_event_age,
                f"event age {age} <= {config.max_event_age}",
                "breakout_not_fresh",
            ),
            _dependent(
                side,
                "close_beyond_level",
                extension > 0,
                f"extension {extension} ATR",
                "breakout_not_beyond_level",
            ),
        )
        return Proposal(
            outcome=outcome,
            direction=side if outcome.met else None,
            score=_clip(_HUNDRED * (1 - previous)) if outcome.met else None,
            explanation=f"previous ATR% rank {previous}, breakout {breakout.state}",
            measurements={
                "previous_rank": (previous, "1"),
                "event_age": (age, "bars"),
                "extension_atr": (extension, "atr"),
            },
            invalidation=(f"evidence_state_change:{BREAKOUT.name}",),
        )


# --- Liquidity Sweep (hypothesis) -----------------------------------------------------


class LiquiditySweepConfig(StrategyConfig):
    """No extra parameters: pool, probe and reclaim come from the stop-hunt evidence."""


class LiquiditySweep(Strategy):
    """Fade a probe through a pivot pool that closed back inside (hypothesis).

    Event: ``stop_hunt_up_candidate`` (short) or ``stop_hunt_down_candidate`` (long):
    the probe pierced an untaken pool of confirmed pivots and every close since stayed
    back inside for the evidence's ``confirm_bars``. Confirmation is that reclaim.
    Regime: the trend is not in the direction of the probe. Score: penetration in bps,
    capped at 100. Nothing here says that stops were hunted or who traded.
    """

    definition = StrategyDefinition(
        name="liquidity-sweep",
        version="1",
        family="liquidity_sweep",
        description="reversal after a reclaimed pivot-pool probe (SMC hypothesis)",
        priority=50,
        requirements=(_STOP_HUNT, _TREND),
        applicable_regime="range or a trend not aligned with the probe",
        maturity="hypothesis",
    )
    config_type: ClassVar[type[StrategyConfig]] = LiquiditySweepConfig

    def propose(self, inputs: RuleInputs) -> Proposal:
        hunt, trend = inputs.evidence["stop_hunt"], inputs.evidence["trend"]
        side: Direction | None = {
            "stop_hunt_up_candidate": "short",
            "stop_hunt_down_candidate": "long",
        }.get(hunt.state)  # type: ignore[assignment]
        measurements: dict[str, tuple[Decimal, str]] = {}
        invalidation: tuple[str, ...] = (f"evidence_state_change:{STOP_HUNT.name}",)
        if side is not None:
            level = hunt.measurement("pool_level")
            measurements = {
                "pool_level": (level, "price"),
                "penetration_bps": (hunt.measurement("penetration_bps"), "bps"),
            }
            beyond = "at_or_above" if side == "short" else "at_or_below"
            invalidation += (f"close_{beyond}_pool:{level}",)
        outcome = all_of(
            Check("reclaimed_probe", side is not None, f"stop-hunt state {hunt.state}", "no_event"),
            Check(
                "probe_without_conflicts",
                not _conflicts(hunt),
                f"conflicts: {list(_conflicts(hunt)) or 'none'}",
                "evidence_contradiction",
            ),
            _trend_not_opposed(trend, side),
        )
        return Proposal(
            outcome=outcome,
            direction=side if outcome.met else None,
            score=_clip(_strength(hunt)) if outcome.met else None,
            explanation=f"stop-hunt {hunt.state} (hypothesis), trend {trend.state}",
            measurements=measurements,
            invalidation=invalidation,
        )


# --- Divergence -----------------------------------------------------------------------


class DivergenceConfig(StrategyConfig):
    """Bars since the confirmation of the pivot that completed the divergence."""

    max_pivot_age: Annotated[int, Field(ge=0, le=1000)] = 3


class Divergence(Strategy):
    """Fade a fresh price/RSI divergence once a close turns in its direction.

    Event: ``bullish`` (lower low, higher RSI) or ``bearish`` divergence of the last two
    confirmed pivots, the last one confirmed at most ``max_pivot_age`` bars ago.
    Confirmation: the last close beyond the previous close in the signal direction.
    Regime: any (counter-swing); ``conflicting`` is a contradiction. Score: 2 x |RSI
    change| between the pivots, capped at 100. No momentum filter: the divergence
    already reads RSI, so a momentum condition would count it twice.
    """

    definition = StrategyDefinition(
        name="divergence",
        version="1",
        family="divergence",
        description="fresh RSI/pivot divergence with a turning close",
        priority=35,
        requirements=(_DIVERGENCE,),
        applicable_regime="any; counter-swing exhaustion",
    )
    config_type: ClassVar[type[StrategyConfig]] = DivergenceConfig

    def _pivot_age(self, inputs: RuleInputs, evidence: MarketEvidence, kind: str) -> int:
        parameters = dict(evidence.parameters)
        span, lookback = int(parameters["pivot_span"]), int(parameters["lookback"])
        window = evidence.inputs[0]
        bars = [
            bar
            for bar in inputs.segment.bars
            if window.window_start < bar.end_at <= window.window_end
        ]
        if len(bars) != window.count:
            raise MissingInput("the divergence window is not inside the visible bars")
        recent = tuple(bars[-lookback:])
        pivots = [p for p in confirmed_pivots(recent, span) if p.kind == kind]
        if not pivots:
            raise MissingInput("no confirmed pivot behind the divergence")
        return len(recent) - 1 - pivots[-1].confirmed_index

    def propose(self, inputs: RuleInputs) -> Proposal:
        config = self.config
        assert isinstance(config, DivergenceConfig)
        divergence = inputs.evidence["divergence"]
        side: Direction | None = {"bullish": "long", "bearish": "short"}.get(divergence.state)  # type: ignore[assignment]
        bars = inputs.segment.bars
        turn = bars[-1].close - bars[-2].close
        measurements: dict[str, tuple[Decimal, str]] = {"close_change": (turn, "price")}
        age = 0
        rsi_change = Decimal(0)
        if side is not None:
            kind = "low" if side == "long" else "high"
            age = self._pivot_age(inputs, divergence, kind)
            rsi_change = divergence.measurement(f"{kind}_rsi_change")
            measurements |= {
                "pivot_age": (Decimal(age), "bars"),
                "rsi_change": (rsi_change, "%"),
            }
        reason = "evidence_contradiction" if divergence.state == "conflicting" else "no_event"
        outcome = all_of(
            Check("divergence", side is not None, f"divergence {divergence.state}", reason),
            _dependent(
                side,
                "divergence_fresh",
                age <= config.max_pivot_age,
                f"pivot confirmed {age} bars ago <= {config.max_pivot_age}",
                "event_not_fresh",
            ),
            _dependent(
                side,
                "close_turns",
                turn > 0 if side == "long" else turn < 0,
                f"close change {turn}",
                "not_confirmed",
            ),
        )
        return Proposal(
            outcome=outcome,
            direction=side if outcome.met else None,
            score=_clip(2 * abs(rsi_change)) if outcome.met else None,
            explanation=f"divergence {divergence.state}, close change {turn}",
            measurements=measurements,
            invalidation=(f"evidence_state_change:{DIVERGENCE.name}",),
        )


# --- Market Rotation ------------------------------------------------------------------


def series_key(series: SeriesId) -> str:
    """Declared identity of a universe member: origin, dataset and version."""

    return "|".join(
        (
            series.venue,
            series.market,
            series.instrument,
            series.source,
            series.dataset,
            series.version,
        )
    )


class MarketRotationConfig(StrategyConfig):
    """Declared universe, relative-return lookback, minimum size and minimum excess.

    ``universe`` holds sorted, unique ``series_key`` values fixed before evaluation;
    it is part of the parameters fingerprint. Empty means no universe: abstain.
    """

    universe: tuple[str, ...] = ()
    lookback: Annotated[int, Field(gt=0, le=10_000)] = 24
    min_members: Annotated[int, Field(ge=3, le=1000)] = 3
    min_excess: Annotated[ExactDecimal, Field(gt=0, lt=1)] = Decimal("0.005")

    @model_validator(mode="after")
    def validate_universe(self) -> Self:
        if list(self.universe) != sorted(set(self.universe)):
            raise ValueError("the universe must be sorted and unique")
        if self.universe and len(self.universe) < self.min_members:
            raise ValueError("the declared universe is smaller than the minimum")
        return self

    @property
    def required(self) -> int:
        return max(self.atr_period + 1, self.lookback + 1)


class MarketRotation(Strategy):
    """Long the strongest, short the weakest member of a declared comparable universe.

    Event: the series has the highest (lowest) ``lookback`` return of the universe and
    beats (trails) the universe median by ``min_excess``. The universe is declared in
    the parameters; every declared member must be supplied and no other. Comparable
    coverage: every member shares venue, market and quote unit, has a valid contiguous
    window at the step and ends at the same bar. Otherwise the strategy abstains
    (``universe_insufficient`` / ``universe_incomparable``). The windows read are
    recorded as peer inputs. Score: excess in bps, capped at 100. Regime: any; it is
    cross-sectional, not directional on the market.
    """

    definition = StrategyDefinition(
        name="market-rotation",
        version="1",
        family="rotation",
        description="cross-sectional relative strength extreme in a declared universe",
        priority=60,
        requirements=(),
        applicable_regime="any; needs a declared universe with comparable coverage",
    )
    config_type: ClassVar[type[StrategyConfig]] = MarketRotationConfig

    def _returns(self, inputs: RuleInputs) -> tuple[dict[str, Decimal], tuple[EvidenceInput, ...]]:
        config = self.config
        assert isinstance(config, MarketRotationConfig) and inputs.as_of is not None
        own = inputs.segment
        series, step, last = own.series, own.step, own.bars[-1].end_at
        declared = set(config.universe)
        if not declared:
            raise Abstain("universe_insufficient", "no universe declared in the parameters")
        if series_key(series) not in declared:
            raise Abstain(f"universe_incomparable:{series.instrument}", "series not declared")
        origin = (series.venue, series.market, series.unit)
        result = {series_key(series): own.bars[-1].close / own.bars[-1 - config.lookback].close - 1}
        windows: list[EvidenceInput] = []
        for peer in inputs.peers:
            key, name = series_key(peer.series), peer.series.instrument
            if (
                key not in declared
                or key in result
                or (peer.series.venue, peer.series.market, peer.series.unit) != origin
            ):
                raise Abstain(f"universe_incomparable:{name}", "member not declared or comparable")
            segment = visible_segment(
                peer.bars,
                peer.series,
                step,
                inputs.as_of,
                required=config.required,
                stale_after=config.validity_bars,
            )
            if segment.quality != "valid" or segment.bars[-1].end_at != last:
                raise Abstain(
                    f"universe_incomparable:{name}",
                    f"member coverage {segment.quality} or not aligned to {last.isoformat()}",
                )
            bars = segment.bars
            result[key] = bars[-1].close / bars[-1 - config.lookback].close - 1
            windows.append(segment.evidence_input())
        missing = sorted(declared - result.keys())
        if missing:
            names = ",".join(key.split("|")[2] for key in missing)
            raise Abstain(f"universe_insufficient:{names}", "declared members not supplied")
        return result, tuple(windows)

    def propose(self, inputs: RuleInputs) -> Proposal:
        config = self.config
        assert isinstance(config, MarketRotationConfig)
        returns, windows = self._returns(inputs)
        name = series_key(inputs.segment.series)
        ordered = sorted(returns.values())
        middle = len(ordered) // 2
        median = (
            ordered[middle] if len(ordered) % 2 else (ordered[middle - 1] + ordered[middle]) / 2
        )
        mine = returns[name]
        rank = 1 + sum(1 for value in returns.values() if value > mine)
        excess = mine - median
        side: Direction | None = None
        if rank == 1 and mine != ordered[-2]:
            side = "long"
        elif rank == len(returns) and mine != ordered[1]:
            side = "short"
        outcome = all_of(
            Check(
                "extreme_rank",
                side is not None,
                f"rank {rank} of {len(returns)} (ties are not extremes)",
                "rank_not_extreme",
            ),
            _dependent(
                side,
                "excess_over_median",
                abs(excess) >= config.min_excess,
                f"excess {excess} vs {config.min_excess}",
                "excess_below_threshold",
            ),
        )
        return Proposal(
            outcome=outcome,
            direction=side if outcome.met else None,
            score=_clip(10_000 * abs(excess)) if outcome.met else None,
            explanation=f"rank {rank} of {len(returns)}, return {mine}, median {median}",
            measurements={
                "relative_return": (mine, "1"),
                "universe_median": (median, "1"),
                "rank": (Decimal(rank), "rank"),
                "members": (Decimal(len(returns)), "count"),
            },
            invalidation=("rank_change:market-rotation",),
            peer_inputs=windows,
        )


# --- Multi-Timeframe Confirmation -----------------------------------------------------


class MultiTimeframeConfig(StrategyConfig):
    """Longest horizon of the multi-timeframe combination, in minutes."""

    higher_minutes: Annotated[int, Field(gt=0, le=60 * 24 * 7)] = 60


class MultiTimeframeConfirmation(Strategy):
    """Momentum on the series step confirmed by trends aligned across horizons.

    Event: ``aligned_up``/``aligned_down`` of the multi-timeframe trend combination
    (every horizon valid, current and in agreement) without contradictions. Trigger:
    momentum of the series step on the same side. Regime: aligned trends. Score: the
    combination's strength (weakest horizon). The series-step trend is inside the
    combination, so it is not required again.
    """

    definition = StrategyDefinition(
        name="mtf-confirmation",
        version="1",
        family="multi_timeframe",
        description="momentum confirmed by trends aligned across horizons",
        priority=25,
        requirements=(
            Requirement("mtf", MTF_METHOD, frozenset({MTF_VERSION}), foreign_inputs=True),
            _MOMENTUM,
        ),
        applicable_regime="trend aligned on every declared horizon",
    )
    config_type: ClassVar[type[StrategyConfig]] = MultiTimeframeConfig

    def requirements(self) -> tuple[Requirement, ...]:
        config = self.config
        assert isinstance(config, MultiTimeframeConfig)
        mtf, momentum = self.definition.requirements
        horizon = timedelta(minutes=config.higher_minutes)
        return (
            Requirement(mtf.key, mtf.method, mtf.versions, horizon, foreign_inputs=True),
            momentum,
        )

    def propose(self, inputs: RuleInputs) -> Proposal:
        mtf, momentum = inputs.evidence["mtf"], inputs.evidence["momentum"]
        side: Direction | None = {"aligned_up": "long", "aligned_down": "short"}.get(mtf.state)  # type: ignore[assignment]
        outcome = all_of(
            Check(
                "horizons_aligned",
                side is not None,
                f"multi-timeframe state {mtf.state}",
                "higher_timeframe_not_aligned",
            ),
            _no_contradictions(mtf, "mtf"),
            _dependent(
                side,
                "momentum_confirms",
                side is not None and momentum.state == _MOMENTUM_SIDE[side],
                f"momentum state {momentum.state}",
                "not_confirmed",
            ),
        )
        return Proposal(
            outcome=outcome,
            direction=side if outcome.met else None,
            score=_clip(_strength(mtf)) if outcome.met else None,
            explanation=f"multi-timeframe {mtf.state}, momentum {momentum.state}",
            invalidation=(f"evidence_state_change:{MTF_METHOD}",),
        )


COMPLEMENTARY: tuple[type[Strategy], ...] = (
    VolatilitySqueeze,
    MultiTimeframeConfirmation,
    Divergence,
    VolumeSpike,
    LiquiditySweep,
    MarketRotation,
)


def complementary_evidence(
    bars: Sequence[IndicatorBar],
    series: SeriesId,
    step: timedelta,
    as_of: datetime,
    *,
    higher: tuple[Sequence[IndicatorBar], SeriesId, timedelta] | None = None,
    volatility: VolatilityConfig | None = None,
    levels: LevelsConfig | None = None,
    spike: SpikeConfig | None = None,
    stop_hunt: StopHuntConfig | None = None,
    trend: TrendConfig | None = None,
) -> tuple[MarketEvidence, ...]:
    """Publish the extra evidence the complementary catalog reads (F3.1 and F3.4).

    ``higher`` adds the trend of a longer horizon and its multi-timeframe combination
    with the series-step trend. Breakout, trend and momentum come from
    ``standard_evidence``.
    """

    segment = visible_segment(bars, series, step, as_of, required=1, stale_after=2)
    result = [
        classify_volatility(bars, series, step, as_of, volatility),
        classify_divergence(bars, series, step, as_of, levels),
        classify_spike(segment, spike),
        classify_stop_hunt(segment, stop_hunt),
    ]
    if higher is not None:
        higher_bars, higher_series, higher_step = higher
        own = classify_trend(bars, series, step, as_of, trend)
        longer = classify_trend(higher_bars, higher_series, higher_step, as_of, trend)
        result.append(combine_trends([own, longer], as_of))
    return tuple(result)
