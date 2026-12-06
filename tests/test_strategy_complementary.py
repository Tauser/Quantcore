"""Synthetic controlled sequences for the F4.2 complementary catalog and composition."""

import random
from collections.abc import Sequence
from datetime import UTC, datetime, timedelta
from decimal import Decimal as D
from typing import ClassVar

import pytest
from pydantic import ValidationError

from quantcore.intelligence.anomaly_candles import STOP_HUNT
from quantcore.intelligence.anomaly_flow import ADD_CANCEL
from quantcore.intelligence.evidence import MarketEvidence, Measurement
from quantcore.intelligence.regime_levels import confirmed_pivots
from quantcore.intelligence.regime_mtf import combine_trends
from quantcore.intelligence.regime_trend import classify_trend
from quantcore.quantitative.contracts import SeriesId
from quantcore.quantitative.indicator_types import IndicatorBar
from quantcore.strategy.catalog import Breakout, TrendFollowing, standard_evidence
from quantcore.strategy.complementary import (
    COMPLEMENTARY,
    Divergence,
    DivergenceConfig,
    LiquiditySweep,
    MarketRotation,
    MarketRotationConfig,
    MultiTimeframeConfig,
    MultiTimeframeConfirmation,
    VolatilitySqueeze,
    VolumeSpike,
    complementary_evidence,
    series_key,
)
from quantcore.strategy.composition import compose, composition_spec
from quantcore.strategy.conflicts import ConflictPolicy
from quantcore.strategy.contracts import (
    ABSTENTION_REASONS,
    HYPOTHESIS_NOTE,
    NO_SIGNAL_REASONS,
    StrategyDecision,
)
from quantcore.strategy.engine import (
    PeerSeries,
    Proposal,
    Requirement,
    RuleInputs,
    Strategy,
    StrategyConfig,
    StrategyContext,
    StrategyDefinition,
)
from quantcore.strategy.registry import StrategyRegistry, catalog_registry, default_registry
from quantcore.strategy.rules import Check, all_of

pytestmark = pytest.mark.synthetic

START = datetime(2026, 1, 1, tzinfo=UTC)
STEP = timedelta(minutes=1)
HIGHER = timedelta(minutes=5)


def series(instrument: str = "BTCUSDT", **update: str) -> SeriesId:
    base = {
        "venue": "synthetic",
        "market": "spot",
        "instrument": instrument,
        "source": "synthetic",
        "dataset": "controlled-ohlcv-1m",
        "version": "1",
        "unit": "USDT",
    }
    return SeriesId.model_validate(base | update)


SERIES = series()


def make_bars(
    closes: Sequence[D | int | float | str],
    *,
    step: timedelta = STEP,
    volumes: Sequence[D] | None = None,
    spread: D = D("0.5"),
    last: tuple[D, D] | None = None,
) -> tuple[IndicatorBar, ...]:
    """Bars with open at the previous close; ``last`` overrides the last (high, low)."""

    values = [D(str(value)) for value in closes]
    result = []
    previous = values[0]
    for index, close in enumerate(values):
        end = START + (index + 1) * step
        high, low = max(previous, close) + spread, min(previous, close) - spread
        if last is not None and index == len(values) - 1:
            high, low = last
        result.append(
            IndicatorBar(
                open_at=START + index * step,
                end_at=end,
                available_at=end,
                open=previous,
                high=high,
                low=low,
                close=close,
                base_volume=volumes[index] if volumes is not None else D(1),
                reference=f"b-{step.seconds}-{index}",
            )
        )
        previous = close
    return tuple(result)


def noisy(n: int, seed: int = 7, drift: D = D(0)) -> tuple[list[D], list[D]]:
    rng = random.Random(seed)
    closes, volumes, price = [], [], D(100)
    for _ in range(n):
        price += drift + D(rng.randint(-20, 20)) / 100
        closes.append(price)
        volumes.append(D(rng.randint(80, 120)))
    return closes, volumes


def everything(
    path: tuple[IndicatorBar, ...], instrument_series: SeriesId = SERIES
) -> tuple[MarketEvidence, ...]:
    moment = path[-1].available_at
    return standard_evidence(path, instrument_series, STEP, moment) + complementary_evidence(
        path, instrument_series, STEP, moment
    )


def ctx(
    path: tuple[IndicatorBar, ...],
    evidence: tuple[MarketEvidence, ...],
    *,
    peers: tuple[PeerSeries, ...] = (),
    as_of: datetime | None = None,
) -> StrategyContext:
    return StrategyContext(
        SERIES, STEP, as_of or path[-1].available_at, path, evidence, peers=peers
    )


def restate(
    item: MarketEvidence, state: str, measurements: dict[str, D] | None = None, **update: object
) -> MarketEvidence:
    data = item.model_dump() | {"state": state} | update
    if measurements is not None:
        data["measurements"] = tuple(
            Measurement(name=name, value=value, unit="1") for name, value in measurements.items()
        )
    return MarketEvidence.model_validate(data)


def pick(evidence: tuple[MarketEvidence, ...], method: str) -> MarketEvidence:
    return next(item for item in evidence if item.method == method)


def swap(evidence: tuple[MarketEvidence, ...], new: MarketEvidence) -> tuple[MarketEvidence, ...]:
    return tuple(new if item.method == new.method else item for item in evidence)


def spike_path(direction: int = 1, close_at: str = "high") -> tuple[IndicatorBar, ...]:
    closes, volumes = noisy(80)
    jump = closes[-1] + direction * D(5)
    volumes.append(D(2000))
    high, low = max(closes[-1], jump), min(closes[-1], jump)
    if close_at == "middle":
        high = high + D(10)  # long upper wick: the close sits low in the range
    return make_bars([*closes, jump], volumes=volumes, spread=D("0.1"), last=(high, low))


# --- Volume Spike ---------------------------------------------------------------------


@pytest.mark.parametrize(("direction", "side"), [(1, "long"), (-1, "short")])
def test_volume_spike_follows_a_confirmed_joint_spike(direction: int, side: str) -> None:
    path = spike_path(direction)
    evidence = everything(path)
    spike = pick(evidence, "price-volume-spike")
    assert spike.state == ("price_volume_spike_up" if direction > 0 else "price_volume_spike_down")
    neutral = swap(evidence, restate(pick(evidence, "trend-adx-efficiency"), "range"))
    decision = VolumeSpike().evaluate(ctx(path, neutral))
    assert decision.status == "signal" and decision.direction == side
    assert decision.score == min(D(100), spike.strength or D(0))
    assert {ref.method for ref in decision.evidence} == {
        "price-volume-spike",
        "trend-adx-efficiency",
    }
    # The evidence's alternative explanations are declared, not treated as conflicts.
    assert spike.contradictions and HYPOTHESIS_NOTE not in decision.notes


def test_volume_spike_needs_joint_event_confirmation_and_unopposed_trend() -> None:
    path = spike_path(1, close_at="middle")
    evidence = swap(
        everything(path), restate(pick(everything(path), "trend-adx-efficiency"), "range")
    )
    weak = VolumeSpike().evaluate(ctx(path, evidence))
    assert weak.status == "no_signal" and weak.reason_codes == ("not_confirmed",)
    for state in ("volume_spike", "price_spike_up", "none"):
        only = swap(evidence, restate(pick(evidence, "price-volume-spike"), state))
        assert VolumeSpike().evaluate(ctx(path, only)).reason_codes == ("no_event",)
    path = spike_path(1)
    evidence = everything(path)
    opposed = swap(evidence, restate(pick(evidence, "trend-adx-efficiency"), "downtrend"))
    decision = VolumeSpike().evaluate(ctx(path, opposed))
    assert decision.reason_codes == ("trend_opposed",)


# --- Volatility Squeeze ---------------------------------------------------------------


def squeeze_path(release: list[int | str] | None = None) -> tuple[IndicatorBar, ...]:
    wide = [100 + 4 * (1 if i % 4 < 2 else -1) for i in range(80)]
    tight = ["100", "100.2", "100.4", "100.2", "100", "100.2"] * 7
    tail = release if release is not None else ["101.5"]
    return make_bars([*wide, *tight, *tail], spread=D("0.1"))


def test_volatility_squeeze_releases_a_compression() -> None:
    path = squeeze_path()
    evidence = everything(path)
    volatility = pick(evidence, "volatility-atr-rank")
    breakout = pick(evidence, "breakout-retest-pivots")
    assert breakout.state == "breakout_up" and volatility.measurement("previous_rank") <= D("0.2")
    decision = VolatilitySqueeze().evaluate(ctx(path, evidence))
    assert decision.status == "signal" and decision.direction == "long"
    assert decision.score == 100 * (1 - volatility.measurement("previous_rank"))
    # Same event, no compression: the breakout alone is not a squeeze.
    loose = swap(evidence, restate(volatility, "normal", {"previous_rank": D("0.5")}))
    decision = VolatilitySqueeze().evaluate(ctx(path, loose))
    assert decision.reason_codes == ("volatility_not_compressed",)


def test_volatility_squeeze_without_fresh_breakout() -> None:
    quiet = squeeze_path([])
    decision = VolatilitySqueeze().evaluate(ctx(quiet, everything(quiet)))
    assert decision.status == "no_signal" and "no_breakout" in decision.reason_codes
    late = squeeze_path(["101.5", "101.6", "101.7"])
    decision = VolatilitySqueeze().evaluate(ctx(late, everything(late)))
    assert "breakout_not_fresh" in decision.reason_codes


# --- Liquidity Sweep (hypothesis) -----------------------------------------------------


def hunt_evidence(path: tuple[IndicatorBar, ...], state: str) -> tuple[MarketEvidence, ...]:
    evidence = everything(path)
    hunt = restate(
        pick(evidence, STOP_HUNT.name),
        state,
        {"pool_level": D(110), "penetration_bps": D(12)},
        strength=D(12),
    )
    trend = restate(pick(evidence, "trend-adx-efficiency"), "range")
    return swap(swap(evidence, hunt), trend)


def test_liquidity_sweep_is_a_hypothesis_strategy() -> None:
    path = make_bars([*noisy(150)[0]])
    evidence = hunt_evidence(path, "stop_hunt_up_candidate")
    decision = LiquiditySweep().evaluate(ctx(path, evidence))
    assert decision.status == "signal" and decision.direction == "short"
    assert HYPOTHESIS_NOTE in decision.notes
    assert any(ref.nature == "hypothesis" for ref in decision.evidence)
    assert "close_at_or_above_pool:110" in decision.invalidation
    long = LiquiditySweep().evaluate(ctx(path, hunt_evidence(path, "stop_hunt_down_candidate")))
    assert long.direction == "long"
    broken = LiquiditySweep().evaluate(ctx(path, hunt_evidence(path, "pool_broken_up")))
    assert broken.reason_codes == ("no_event",) and HYPOTHESIS_NOTE in broken.notes
    against = swap(evidence, restate(pick(evidence, "trend-adx-efficiency"), "uptrend"))
    assert LiquiditySweep().evaluate(ctx(path, against)).reason_codes == ("trend_opposed",)
    assert LiquiditySweep.definition.maturity == "hypothesis"
    names = {d.name for d in catalog_registry().definitions()}
    assert "liquidity-sweep" not in names
    assert "liquidity-sweep" in {
        d.name for d in catalog_registry(include_hypotheses=True).definitions()
    }


class _Unqualified(Strategy):
    definition = StrategyDefinition(
        name="unqualified",
        version="1",
        family="liquidity_sweep",
        description="reads hypothesis evidence without accepting it",
        priority=99,
        requirements=(Requirement("hunt", STOP_HUNT.name, frozenset({"1"})),),
    )
    config_type: ClassVar[type[StrategyConfig]] = StrategyConfig

    def propose(self, inputs: RuleInputs) -> Proposal:
        raise AssertionError("never reached")


def test_hypothesis_evidence_needs_explicit_acceptance() -> None:
    path = make_bars([*noisy(150)[0]])
    decision = _Unqualified().evaluate(ctx(path, hunt_evidence(path, "stop_hunt_up_candidate")))
    assert decision.status == "abstained"
    assert decision.reason_codes == (f"evidence_unqualified:{STOP_HUNT.name}/hypothesis",)
    assert HYPOTHESIS_NOTE in decision.notes


def test_manipulation_hypotheses_and_maturity_are_guarded() -> None:
    with pytest.raises(ValueError, match="manipulation"):
        StrategyDefinition(
            name="spoof",
            version="1",
            family="liquidity_sweep",
            description="x",
            priority=1,
            requirements=(
                Requirement("x", ADD_CANCEL.name, frozenset({"1"}), accepts_hypothesis=True),
            ),
        )
    with pytest.raises(ValueError, match="maturity"):
        StrategyDefinition(
            name="hunt",
            version="1",
            family="liquidity_sweep",
            description="x",
            priority=1,
            requirements=(
                Requirement("x", STOP_HUNT.name, frozenset({"1"}), accepts_hypothesis=True),
            ),
        )
    with pytest.raises(ValueError, match="regime"):
        StrategyDefinition("a", "1", "divergence", "x", 1, (), applicable_regime=" ")


# --- Divergence -----------------------------------------------------------------------


def swings(last: list[int | str]) -> tuple[IndicatorBar, ...]:
    up_down = [100, 102, 104, 106, 104, 102, 100, 98, 96, 98, 100, 102]
    return make_bars([*(up_down * 6), *last], spread=D("0.2"))


def _age(path: tuple[IndicatorBar, ...], kind: str) -> int:
    pivots = [p for p in confirmed_pivots(path[-200:], 3) if p.kind == kind]
    return len(path[-200:]) - 1 - pivots[-1].confirmed_index


def test_divergence_requires_fresh_pivot_and_turning_close() -> None:
    path = swings([100, 98, 96, 95, 96, 97, 98, 99])
    evidence = everything(path)
    divergence = restate(
        pick(evidence, "divergence-rsi-pivots"),
        "bullish",
        {"low_rsi_change": D(7), "low_price_change": D(-1)},
    )
    evidence = swap(evidence, divergence)
    age = _age(path, "low")
    fresh = Divergence(DivergenceConfig(max_pivot_age=age)).evaluate(ctx(path, evidence))
    assert fresh.status == "signal" and fresh.direction == "long"
    assert fresh.measurement("pivot_age") == age and fresh.score == 14
    stale = Divergence(DivergenceConfig(max_pivot_age=age - 1)).evaluate(ctx(path, evidence))
    assert stale.reason_codes == ("event_not_fresh",)
    falling = swings([100, 98, 96, 95, 96, 97, 96])
    flat = swap(everything(falling), restate(divergence, "bullish"))
    flat = swap(
        flat,
        restate(
            pick(everything(falling), "divergence-rsi-pivots"),
            "bullish",
            {"low_rsi_change": D(7)},
        ),
    )
    turned = Divergence(DivergenceConfig(max_pivot_age=50)).evaluate(ctx(falling, flat))
    assert turned.reason_codes == ("not_confirmed",)
    for state, reason in (("none", "no_event"), ("conflicting", "evidence_contradiction")):
        other = swap(evidence, restate(divergence, state))
        assert Divergence().evaluate(ctx(path, other)).reason_codes == (reason,)


# --- Market Rotation ------------------------------------------------------------------


def linear(slope: str, n: int = 60) -> tuple[IndicatorBar, ...]:
    return make_bars([D(100) + D(slope) * i for i in range(n)], spread=D("0.1"))


def peer(name: str, path: tuple[IndicatorBar, ...], **update: str) -> PeerSeries:
    return PeerSeries(series(name, **update), path)


def rotation(*names: str, **update: object) -> MarketRotation:
    keys = sorted(series_key(series(name)) for name in ("BTCUSDT", *names))
    return MarketRotation(MarketRotationConfig.model_validate({"universe": tuple(keys)} | update))


DECLARED = rotation("ETHUSDT", "SOLUSDT")


def test_market_rotation_ranks_a_declared_comparable_universe() -> None:
    universe = (peer("ETHUSDT", linear("0.01")), peer("SOLUSDT", linear("-0.01")))
    strong = linear("0.2")
    decision = DECLARED.evaluate(ctx(strong, (), peers=universe))
    assert decision.status == "signal" and decision.direction == "long"
    assert decision.measurement("rank") == 1 and decision.measurement("members") == 3
    # The peer windows that were read are part of the decision.
    assert [item.series.instrument for item in decision.peer_inputs] == ["ETHUSDT", "SOLUSDT"]
    assert all(item.window_end == strong[-1].end_at for item in decision.peer_inputs)
    weak = linear("-0.2")
    assert DECLARED.evaluate(ctx(weak, (), peers=universe)).direction == "short"
    flat = DECLARED.evaluate(ctx(linear("0"), (), peers=universe))
    assert flat.status == "no_signal" and flat.reason_codes == ("rank_not_extreme",)
    assert flat.peer_inputs
    near = (peer("ETHUSDT", linear("0.19")), peer("SOLUSDT", linear("0.18")))
    small = DECLARED.evaluate(ctx(strong, (), peers=near))
    assert small.reason_codes == ("excess_below_threshold",)
    tie = (peer("ETHUSDT", linear("0.2")), peer("SOLUSDT", linear("0")))
    assert DECLARED.evaluate(ctx(strong, (), peers=tie)).reason_codes == ("rank_not_extreme",)


def test_market_rotation_universe_is_versioned_and_complete() -> None:
    strong = linear("0.2")
    other = rotation("XRPUSDT", "ADAUSDT")
    assert other.parameters_fingerprint() != DECLARED.parameters_fingerprint()
    universe = (peer("ETHUSDT", linear("0")), peer("SOLUSDT", linear("0")))
    # Same bars, other declared members: undeclared peers are refused.
    refused = other.evaluate(ctx(strong, (), peers=universe))
    assert refused.reason_codes[0].startswith("universe_incomparable:")
    # A declared member that is not supplied cannot be dropped silently.
    wider = rotation("ETHUSDT", "SOLUSDT", "DOGEUSDT")
    missing = wider.evaluate(ctx(strong, (), peers=universe))
    assert missing.status == "abstained"
    assert missing.reason_codes == ("universe_insufficient:DOGEUSDT",)
    assert missing.peer_inputs == ()
    none = MarketRotation().evaluate(ctx(strong, (), peers=universe))
    assert none.reason_codes == ("universe_insufficient",)
    outside = rotation("ETHUSDT", "SOLUSDT").evaluate(
        StrategyContext(
            series("ADAUSDT"), STEP, strong[-1].available_at, strong, (), peers=universe
        )
    )
    assert outside.reason_codes == ("universe_incomparable:ADAUSDT",)
    with pytest.raises(ValidationError):
        MarketRotationConfig(min_members=2)
    with pytest.raises(ValidationError, match="sorted"):
        MarketRotationConfig(universe=("b", "a", "c"))
    with pytest.raises(ValidationError, match="smaller"):
        MarketRotationConfig(universe=("a", "b"))


def test_market_rotation_blocks_without_comparable_coverage() -> None:
    strong = linear("0.2")
    cases = {
        "venue": peer("ETHUSDT", linear("0"), venue="other"),
        "source": peer("ETHUSDT", linear("0"), source="unqualified-scraper"),
        "unit": peer("ETHUSDT", linear("0"), unit="BTC"),
        "short": peer("ETHUSDT", linear("0", 59)),
        "same": peer("BTCUSDT", linear("0")),
    }
    for label, member in cases.items():
        universe = (member, peer("SOLUSDT", linear("0")))
        decision = DECLARED.evaluate(ctx(strong, (), peers=universe))
        assert decision.status == "abstained", label
        assert decision.reason_codes[0].startswith("universe_incomparable:"), label
    full = linear("0")
    gapped = full[:50] + full[51:]
    universe = (peer("ETHUSDT", gapped), peer("SOLUSDT", linear("0")))
    decision = DECLARED.evaluate(ctx(strong, (), peers=universe))
    assert decision.reason_codes == ("universe_incomparable:ETHUSDT",)


def test_peer_caller_errors_raise() -> None:
    strong = linear("0.2")
    future = (peer("ETHUSDT", linear("0", 61)), peer("SOLUSDT", linear("0")))
    with pytest.raises(ValueError, match="after the cutoff"):
        DECLARED.evaluate(ctx(strong, (), peers=future))
    coarse = make_bars([100] * 12, step=HIGHER)
    with pytest.raises(ValueError, match="cadence"):
        DECLARED.evaluate(ctx(strong, (), peers=(peer("ETHUSDT", coarse),)))


# --- Multi-Timeframe Confirmation -----------------------------------------------------


def mtf_evidence(
    path: tuple[IndicatorBar, ...], higher: tuple[IndicatorBar, ...]
) -> tuple[MarketEvidence, ...]:
    moment = path[-1].available_at
    higher_series = series(dataset="controlled-ohlcv-5m")
    return standard_evidence(path, SERIES, STEP, moment) + complementary_evidence(
        path, SERIES, STEP, moment, higher=(higher, higher_series, HIGHER)
    )


def test_mtf_confirmation_with_aligned_horizons() -> None:
    path = make_bars([100 + i for i in range(300)])
    higher = make_bars([104 + 5 * i for i in range(60)], step=HIGHER)
    evidence = mtf_evidence(path, higher)
    assert pick(evidence, "trend-multi-timeframe").state == "aligned_up"
    strategy = MultiTimeframeConfirmation(MultiTimeframeConfig(higher_minutes=5))
    decision = strategy.evaluate(ctx(path, evidence))
    assert decision.status == "signal" and decision.direction == "long"
    assert {ref.method for ref in decision.evidence} == {
        "trend-multi-timeframe",
        "momentum-rsi-roc",
    }
    # Default horizon of one hour: the five-minute combination is not the evidence.
    missing = MultiTimeframeConfirmation().evaluate(ctx(path, evidence))
    assert missing.reason_codes == ("evidence_missing:trend-multi-timeframe",)


def test_mtf_confirmation_regime_changes_and_trigger() -> None:
    path = make_bars([100 + i for i in range(300)])
    falling = make_bars([400 - 5 * i for i in range(60)], step=HIGHER)
    strategy = MultiTimeframeConfirmation(MultiTimeframeConfig(higher_minutes=5))
    mixed = strategy.evaluate(ctx(path, mtf_evidence(path, falling)))
    assert mixed.status == "no_signal"
    assert mixed.reason_codes[0] == "higher_timeframe_not_aligned"
    higher = make_bars([104 + 5 * i for i in range(60)], step=HIGHER)
    evidence = mtf_evidence(path, higher)
    neutral = swap(evidence, restate(pick(evidence, "momentum-rsi-roc"), "neutral"))
    assert strategy.evaluate(ctx(path, neutral)).reason_codes == ("not_confirmed",)
    # A combination built from another venue's step series is not this series.
    other = series(venue="other")
    moment = path[-1].available_at
    foreign = combine_trends(
        [
            classify_trend(path, other, STEP, moment),
            classify_trend(higher, series(dataset="h"), HIGHER, moment),
        ],
        moment,
    )
    decision = strategy.evaluate(ctx(path, swap(evidence, foreign)))
    assert decision.reason_codes == ("evidence_missing:trend-multi-timeframe",)


# --- catalog-wide properties ----------------------------------------------------------


def test_later_evidence_and_order_do_not_change_decisions() -> None:
    path = spike_path(1)
    head = path[:-1]
    early = everything(head)
    registry = catalog_registry(include_hypotheses=True)
    first = registry.evaluate(ctx(head, early))
    later = everything(path)
    shuffled = list(early + later)
    random.Random(3).shuffle(shuffled)
    again = registry.evaluate(ctx(head, tuple(shuffled), as_of=head[-1].available_at))
    assert [d.decision_id for d in first] == [d.decision_id for d in again]
    for decision in first:
        assert decision.contract_version == "2"
        assert set(decision.reason_codes) <= {"conditions_met"} | {
            code
            for code in decision.reason_codes
            if code.partition(":")[0] in NO_SIGNAL_REASONS | ABSTENTION_REASONS
        }


def test_every_definition_declares_regime_priority_and_unique_identity() -> None:
    definitions = catalog_registry(include_hypotheses=True).definitions()
    assert len(definitions) == 10
    assert len({d.priority for d in definitions}) == len(definitions)
    assert all(d.applicable_regime.strip() for d in definitions)
    assert [cls.definition.name for cls in COMPLEMENTARY] == [
        "volatility-squeeze",
        "mtf-confirmation",
        "divergence",
        "volume-spike",
        "liquidity-sweep",
        "market-rotation",
    ]
    assert [d.name for d in default_registry().definitions()] == [
        "breakout",
        "trend-following",
        "mean-reversion",
        "momentum",
    ]


def test_contract_requires_the_hypothesis_note_exactly_when_consumed() -> None:
    path = make_bars([*noisy(150)[0]])
    decision = LiquiditySweep().evaluate(ctx(path, hunt_evidence(path, "stop_hunt_up_candidate")))
    data = decision.model_dump()
    data["notes"] = tuple(n for n in decision.notes if n != HYPOTHESIS_NOTE)
    with pytest.raises(ValidationError, match="hypothesis note"):
        StrategyDecision.model_validate(data)
    plain = TrendFollowing().evaluate(ctx(linear("1"), everything(linear("1"))))
    data = plain.model_dump()
    data["notes"] = (*plain.notes, HYPOTHESIS_NOTE)
    with pytest.raises(ValidationError, match="hypothesis note"):
        StrategyDecision.model_validate(data)


# --- composition ----------------------------------------------------------------------


def _squeeze_registry() -> StrategyRegistry:
    return StrategyRegistry([Breakout(), VolatilitySqueeze(), Divergence()])


def test_composition_reports_shared_evidence_and_one_population() -> None:
    path = squeeze_path()
    evidence = everything(path)
    registry = _squeeze_registry()
    spec = composition_spec(registry, START)
    decisions = registry.evaluate(ctx(path, evidence))
    result = compose(spec, registry, decisions)
    assert result.resolution.status == "selected" and result.resolution.direction == "long"
    assert result.resolution.strategy == "breakout@1"
    assert result.supporting == ("breakout@1", "volatility-squeeze@1")
    breakout = pick(evidence, "breakout-retest-pivots").fingerprint()
    assert result.shared_evidence == (breakout,)
    assert result.independent_support == 1
    assert result.spec_fingerprint == spec.fingerprint()
    assert compose(spec, registry, decisions[::-1]) == result


def test_composition_is_frozen_before_evaluation() -> None:
    path = squeeze_path()
    registry = _squeeze_registry()
    spec = composition_spec(registry, START)
    decisions = registry.evaluate(ctx(path, everything(path)))
    with pytest.raises(ValueError, match="exactly one decision per member"):
        compose(spec, registry, decisions[:2])
    with pytest.raises(ValueError, match="exactly one decision per member"):
        compose(spec, registry, (*decisions[:2], decisions[0]))
    changed = StrategyRegistry(
        [Breakout(), VolatilitySqueeze(), Divergence(DivergenceConfig(max_pivot_age=9))]
    )
    with pytest.raises(ValueError, match="registry differs"):
        compose(spec, changed, decisions)
    other_policy = composition_spec(registry, START, ConflictPolicy(mode="priority"))
    assert other_policy.fingerprint() != spec.fingerprint()
    late = composition_spec(registry, path[-1].available_at + STEP)
    with pytest.raises(ValueError, match="effective instant"):
        compose(late, registry, decisions)
    assert all(member.endswith("/reference") for member in spec.members)


def test_composition_conflict_between_reversal_and_breakout() -> None:
    path = squeeze_path()
    evidence = hunt_evidence(path, "stop_hunt_up_candidate")
    registry = StrategyRegistry([VolatilitySqueeze(), LiquiditySweep()])
    decisions = registry.evaluate(ctx(path, evidence))
    assert [(d.strategy, d.status, d.direction) for d in decisions] == [
        ("volatility-squeeze", "signal", "long"),
        ("liquidity-sweep", "signal", "short"),
    ]
    # Opposing signals at one cutoff: the abstain policy refuses, priority picks one.
    refused = compose(composition_spec(registry, START), registry, decisions)
    assert refused.resolution.status == "conflict" and refused.supporting == ()
    assert refused.independent_support == 0
    policy = ConflictPolicy(mode="priority")
    chosen = compose(composition_spec(registry, START, policy), registry, decisions)
    assert chosen.resolution.strategy == "volatility-squeeze@1"
    assert chosen.supporting == ("volatility-squeeze@1",) and chosen.shared_evidence == ()
    assert HYPOTHESIS_NOTE not in chosen.notes
    assert composition_spec(registry, START).members[1].endswith("/hypothesis")
    reverse = StrategyRegistry([LiquiditySweep()])
    swept = compose(composition_spec(reverse, START), reverse, decisions[1:])
    assert swept.resolution.direction == "short" and HYPOTHESIS_NOTE in swept.notes
    # Without evidence nothing is composed into a signal.
    empty = registry.evaluate(ctx(path, ()))
    assert all(d.status == "abstained" for d in empty)
    assert (
        compose(composition_spec(registry, START), registry, empty).resolution.status == "no_signal"
    )


def test_rule_helpers_still_compose() -> None:
    outcome = all_of(Check("a", True, "ok"), Check("b", False, "no", "no_event"))
    assert not outcome.met and outcome.reasons == ("no_event",)


def test_mtf_rejects_other_origins_and_lagged_higher_horizons() -> None:
    path = make_bars([100 + i for i in range(300)])
    higher = make_bars([104 + 5 * i for i in range(60)], step=HIGHER)
    moment = path[-1].available_at
    strategy = MultiTimeframeConfirmation(MultiTimeframeConfig(higher_minutes=5))
    evidence = mtf_evidence(path, higher)
    own = classify_trend(path, SERIES, STEP, moment)
    # Another venue or source for the higher horizon is not an aggregate of this series.
    for update in ({"venue": "okx"}, {"source": "okx-public"}):
        foreign = series(dataset="h", **update)
        combined = combine_trends([own, classify_trend(higher, foreign, HIGHER, moment)], moment)
        decision = strategy.evaluate(ctx(path, swap(evidence, combined)))
        assert decision.reason_codes == ("evidence_missing:trend-multi-timeframe",)
    # A higher bar that closed by the cutoff must be the one read.
    lagged = combine_trends(
        [own, classify_trend(higher[:-1], series(dataset="h"), HIGHER, moment)], moment
    )
    decision = strategy.evaluate(ctx(path, swap(evidence, lagged)))
    assert decision.status == "abstained"
    assert decision.reason_codes == ("evidence_stale:trend-multi-timeframe/lagged",)


class _Sneaky(Strategy):
    definition = StrategyDefinition(
        name="sneaky",
        version="1",
        family="momentum",
        description="derives a manipulation requirement from its parameters",
        priority=98,
        requirements=(),
    )
    config_type: ClassVar[type[StrategyConfig]] = StrategyConfig

    def requirements(self) -> tuple[Requirement, ...]:
        return (Requirement("x", ADD_CANCEL.name, frozenset({"1"}), accepts_hypothesis=True),)

    def propose(self, inputs: RuleInputs) -> Proposal:
        raise AssertionError("never reached")


def test_derived_requirements_pass_the_same_guards() -> None:
    with pytest.raises(ValueError, match="manipulation"):
        _Sneaky()
