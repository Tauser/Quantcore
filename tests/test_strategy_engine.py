"""Synthetic controlled sequences for the F4.1 strategy contracts and catalog."""

import math
import random
from datetime import UTC, datetime, timedelta
from decimal import Decimal as D
from decimal import localcontext

import pytest
from pydantic import ValidationError

from quantcore.intelligence.evidence import MarketEvidence
from quantcore.intelligence.fusion import AssetAssessment, FusionRequest, UniverseMember, fuse
from quantcore.intelligence.regime_trend import classify_trend
from quantcore.quantitative.contracts import SeriesId
from quantcore.quantitative.indicator_types import IndicatorBar
from quantcore.quantitative.indicator_volatility import average_true_range
from quantcore.quantitative.indicator_volatility import compute as volatility
from quantcore.strategy.catalog import (
    Breakout,
    BreakoutConfig,
    MeanReversion,
    MeanReversionConfig,
    MomentumStrategy,
    TrendFollowing,
    TrendFollowingConfig,
    standard_evidence,
)
from quantcore.strategy.conflicts import ConflictPolicy, resolve
from quantcore.strategy.contracts import (
    ABSTENTION_REASONS,
    NO_SIGNAL_REASONS,
    REASON_CODES,
    StrategyDecision,
    reference_ratios,
)
from quantcore.strategy.cycle import SignalCycle
from quantcore.strategy.engine import CONTEXT, StrategyContext
from quantcore.strategy.registry import StrategyRegistry, default_registry
from quantcore.strategy.rules import Check, all_of, any_of

pytestmark = pytest.mark.synthetic

START = datetime(2026, 1, 1, tzinfo=UTC)
STEP = timedelta(minutes=1)
SERIES = SeriesId(
    venue="synthetic",
    market="usd-m",
    instrument="BTCUSDT",
    source="synthetic",
    dataset="controlled-ohlcv-1m",
    version="1",
    unit="USDT",
)
OTHER = SERIES.model_copy(update={"venue": "other"})


def bars(
    closes: list[D] | list[int],
    *,
    spread: D = D("0.5"),
    delay: timedelta = timedelta(0),
    skip: frozenset[int] = frozenset(),
    prefix: str = "s",
) -> tuple[IndicatorBar, ...]:
    result = []
    previous = D(closes[0])
    for index, raw in enumerate(closes):
        close = D(raw)
        end = START + (index + 1) * STEP
        if index not in skip:
            result.append(
                IndicatorBar(
                    open_at=START + index * STEP,
                    end_at=end,
                    available_at=end + delay,
                    open=previous,
                    high=max(previous, close) + spread,
                    low=min(previous, close) - spread,
                    close=close,
                    base_volume=D(1),
                    reference=f"{prefix}-{index}",
                )
            )
        previous = close
    return tuple(result)


def uptrend(n: int = 60) -> tuple[IndicatorBar, ...]:
    return bars([100 + i for i in range(n)])


def downtrend(n: int = 60) -> tuple[IndicatorBar, ...]:
    return bars([200 - i for i in range(n)])


def oscillation(last_move: int, amplitude: int = 4) -> tuple[IndicatorBar, ...]:
    wave = [D(str(round(math.sin(math.pi * i / 2), 4))) for i in range(60)]
    closes = [D(100) + amplitude * value for value in wave]
    return bars([*closes, closes[-1] + last_move])


def breakout_path(after: list[int] | None = None) -> tuple[IndicatorBar, ...]:
    cycle = [100, 101, 102, 103, 105, 103, 102, 101, 100, 101, 102, 101, 100, 101, 102, 101]
    return bars(cycle * 2 + [100, 101, 102, 103, 104, 108] + (after or []))


def cutoff(path: tuple[IndicatorBar, ...]) -> datetime:
    return path[-1].available_at


def context(
    path: tuple[IndicatorBar, ...],
    *,
    as_of: datetime | None = None,
    evidence: tuple[MarketEvidence, ...] | None = None,
    fusion: AssetAssessment | None = None,
) -> StrategyContext:
    moment = as_of or cutoff(path)
    if evidence is None:
        evidence = standard_evidence(path, SERIES, STEP, moment)
    return StrategyContext(SERIES, STEP, moment, path, evidence, fusion, "BTC" if fusion else None)


def assessment(**update: object) -> AssetAssessment:
    base: dict[str, object] = {
        "asset": "BTC",
        "market": "usd-m",
        "horizon": STEP,
        "as_of": START,
        "status": "ranked",
        "rank": 1,
        "direction_index": D(40),
        "coverage": D(1),
        "independent_sources": 2,
        "conflict": D(0),
        "uncertainty": D(10),
        "favorable": (),
        "unfavorable": (),
        "neutral": (),
        "factors": (),
        "regimes": (),
        "risks": (),
        "fragility": (),
        "contradictions": (),
        "missing": (),
        "scenarios": (),
        "valid_until": None,
        "invalidation": (),
        "abstention": (),
        "evidence": (),
        "references": (),
        "discarded": (),
    }
    return AssetAssessment.model_validate(base | update)


def short_references(entry: int) -> dict[str, D]:
    entry_d, stop, target = D(entry), D(entry + 6), D(entry - 9)
    risk, reward = reference_ratios(entry_d, stop, target)
    return {
        "entry": entry_d,
        "stop": stop,
        "target": target,
        "estimated_risk": risk,
        "reward_to_risk": reward,
    }


def signal() -> StrategyDecision:
    decision = TrendFollowing().evaluate(context(uptrend()))
    assert decision.status == "signal"
    return decision


# --- catalog behaviour -------------------------------------------------------------


def test_trend_following_long_references_validity_and_traceability() -> None:
    path = uptrend()
    decision = TrendFollowing().evaluate(context(path))
    assert decision.status == "signal" and decision.direction == "long"
    assert decision.reason_codes == ("conditions_met",)
    with localcontext(CONTEXT):
        atr = average_true_range(path, 14)
        assert decision.references is not None
        assert decision.references.entry == path[-1].close
        assert decision.references.stop == path[-1].close - 2 * atr
        assert decision.references.target == path[-1].close + 3 * atr
        assert decision.references.reward_to_risk == D("1.5")
    # The trend evidence expires two bars after the last close and bounds the signal.
    assert decision.valid_until == path[-1].end_at + 2 * STEP
    assert decision.available_at == path[-1].available_at
    assert decision.horizon == 12 * STEP
    assert decision.bar_references == tuple(bar.reference for bar in path)
    assert {item.method for item in decision.evidence} == {
        "trend-adx-efficiency",
        "momentum-rsi-roc",
    }
    assert decision.invalidation[0].startswith("price_at_or_below:")
    assert decision.score is not None and 0 <= decision.score <= 100


def test_trend_following_and_momentum_short_on_downtrend() -> None:
    path = downtrend()
    for strategy in (TrendFollowing(), MomentumStrategy()):
        decision = strategy.evaluate(context(path))
        assert decision.status == "signal" and decision.direction == "short"
        assert decision.references is not None
        assert decision.references.stop > decision.references.entry > decision.references.target
        assert decision.invalidation[0].startswith("price_at_or_above:")


def _restate(item: MarketEvidence, state: str) -> MarketEvidence:
    return MarketEvidence.model_validate(item.model_dump() | {"state": state})


def test_opposed_confirmation_is_no_signal() -> None:
    # Controlled evidence: the same visible inputs with one state flipped.
    path = uptrend()
    trend, momentum, _ = standard_evidence(path, SERIES, STEP, cutoff(path))
    opposed = (trend, _restate(momentum, "negative"))
    decision = TrendFollowing().evaluate(context(path, evidence=opposed))
    assert decision.status == "no_signal" and decision.reason_codes == ("momentum_opposed",)
    against = (_restate(trend, "downtrend"), momentum)
    decision = MomentumStrategy().evaluate(context(path, evidence=against))
    assert decision.status == "no_signal" and decision.reason_codes == ("trend_opposed",)
    neutral = (trend, _restate(momentum, "neutral"))
    assert TrendFollowing().evaluate(context(path, evidence=neutral)).status == "signal"
    assert MomentumStrategy().evaluate(context(path, evidence=neutral)).reason_codes == (
        "regime_mismatch",
    )


def test_breakout_fresh_signal_and_stale_event() -> None:
    path = breakout_path()
    decision = Breakout().evaluate(context(path))
    assert decision.status == "signal" and decision.direction == "long"
    assert decision.measurement("event_age") == 0
    assert decision.score is not None and 0 < decision.score <= 100
    later = breakout_path([109, 110])
    old = Breakout().evaluate(context(later))
    assert old.status == "no_signal" and old.reason_codes == ("breakout_not_fresh",)
    relaxed = Breakout(BreakoutConfig(max_event_age=5)).evaluate(context(later))
    assert relaxed.status == "signal"


def test_breakout_without_event_and_failed_breakout() -> None:
    path = breakout_path()[:-1]
    assert Breakout().evaluate(context(path)).reason_codes == ("no_breakout",)
    failed = breakout_path([100])
    decision = Breakout().evaluate(context(failed))
    assert decision.status == "no_signal" and decision.reason_codes == ("failed_breakout",)


@pytest.mark.parametrize(("move", "amplitude", "direction"), [(-5, 4, "long"), (8, 2, "short")])
def test_mean_reversion_targets_middle_band(move: int, amplitude: int, direction: str) -> None:
    path = oscillation(move, amplitude)
    decision = MeanReversion().evaluate(context(path))
    assert decision.status == "signal" and decision.direction == direction
    assert decision.references is not None
    with localcontext(CONTEXT):
        middle = volatility("bollinger_bands", path, {"period": 20, "multiplier": D(2)})["middle"]
    assert decision.references.target == middle
    assert {item.state for item in decision.evidence} == {"range"}


def test_mean_reversion_requires_range_and_extreme() -> None:
    assert MeanReversion().evaluate(context(uptrend())).reason_codes == (
        "regime_mismatch",
        "inside_bands",
    )
    inside = oscillation(0)
    assert MeanReversion().evaluate(context(inside)).reason_codes == ("inside_bands",)


# --- abstention, warm-up, gaps and staleness ------------------------------------------


def test_warm_up_gap_stale_and_unavailable_inputs_abstain() -> None:
    path = uptrend()
    short = TrendFollowing().evaluate(context(path[:10]))
    assert short.status == "abstained" and short.data_quality == "warm_up"
    assert short.reason_codes[0] == "input_warm_up"
    gapped = bars([100 + i for i in range(60)], skip=frozenset({50}))
    gap = TrendFollowing().evaluate(context(gapped))
    assert gap.reason_codes[0] == "input_gap" and gap.data_quality == "gap"
    late = cutoff(path) + 10 * STEP
    stale = TrendFollowing().evaluate(context(path, as_of=late))
    assert stale.reason_codes[0] == "input_stale"
    hidden = bars([100 + i for i in range(60)], delay=timedelta(hours=2))
    unavailable = TrendFollowing().evaluate(context(hidden, as_of=hidden[-1].end_at))
    assert unavailable.reason_codes[0] == "input_unavailable" and unavailable.bars is None
    for decision in (short, gap, stale, unavailable):
        assert decision.direction is None and decision.references is None
        assert decision.available_at is None and decision.valid_until is None


def test_missing_stale_abstained_and_conflicting_evidence() -> None:
    path = uptrend()
    as_of = cutoff(path)
    trend, momentum, _ = standard_evidence(path, SERIES, STEP, as_of)
    missing = TrendFollowing().evaluate(context(path, evidence=(trend,)))
    assert missing.reason_codes == ("evidence_missing:momentum-rsi-roc",)
    # Evidence of another venue with the same instrument name is not this series.
    foreign = classify_trend(path, OTHER, STEP, as_of)
    other = TrendFollowing().evaluate(context(path, evidence=(foreign, momentum)))
    assert other.reason_codes == ("evidence_missing:trend-adx-efficiency",)
    # Evidence published three bars earlier has expired at the cutoff.
    early = standard_evidence(path[:-3], SERIES, STEP, cutoff(path[:-3]))
    stale = TrendFollowing().evaluate(context(path, evidence=early))
    assert set(stale.reason_codes) == {
        "evidence_stale:trend-adx-efficiency",
        "evidence_stale:momentum-rsi-roc",
    }
    warm = standard_evidence(path[:5], SERIES, STEP, cutoff(path[:5]))
    abstained = TrendFollowing().evaluate(context(path, evidence=warm))
    assert "evidence_abstained:trend-adx-efficiency/warm_up" in abstained.reason_codes
    variant = trend.model_copy(update={"explanation": "republished differently"})
    clash = TrendFollowing().evaluate(context(path, evidence=(trend, variant, momentum)))
    assert clash.reason_codes == ("evidence_conflicting_versions:trend-adx-efficiency",)
    unsupported = trend.model_copy(update={"method_version": "9"})
    version = TrendFollowing().evaluate(context(path, evidence=(unsupported, momentum)))
    assert version.reason_codes == ("evidence_unsupported_version:trend-adx-efficiency/9",)
    for decision in (missing, other, stale, abstained, clash, version):
        assert decision.status == "abstained" and decision.data_quality == "valid"


def test_invalid_references_and_zero_range_abstain() -> None:
    path = bars([D("1.0") + D("0.5") * i for i in range(60)])
    wide = TrendFollowing(TrendFollowingConfig(stop_atr=D(100))).evaluate(context(path))
    assert wide.reason_codes == ("invalid_references",)
    flat = bars([100] * 60, spread=D(0))
    decision = MeanReversion().evaluate(context(flat))
    assert decision.status == "abstained"


# --- causality, determinism and reproduction ------------------------------------------


def test_future_bars_are_rejected_and_future_evidence_ignored() -> None:
    path = uptrend()
    with pytest.raises(ValueError, match="after the cutoff"):
        TrendFollowing().evaluate(context(path, as_of=path[-2].available_at))
    base = TrendFollowing().evaluate(context(path))
    longer = uptrend(64)
    future = standard_evidence(longer, SERIES, STEP, cutoff(longer))
    mixed = (*standard_evidence(path, SERIES, STEP, cutoff(path)), *future)
    assert TrendFollowing().evaluate(context(path, evidence=mixed)) == base
    future_fusion = assessment(as_of=cutoff(path) + STEP, direction_index=D(-80))
    assert TrendFollowing().evaluate(context(path, fusion=future_fusion)) == base


def test_same_inputs_same_decision_in_any_order_and_with_republication() -> None:
    path = breakout_path()
    evidence = standard_evidence(path, SERIES, STEP, cutoff(path))
    first = default_registry().evaluate(context(path, evidence=evidence))
    shuffled = list(evidence * 2)
    random.Random(7).shuffle(shuffled)
    second = default_registry().evaluate(context(path, evidence=tuple(shuffled)))
    assert [d.decision_id for d in first] == [d.decision_id for d in second]
    replay = StrategyDecision.model_validate_json(first[0].model_dump_json())
    assert replay == first[0] and replay.decision_id == first[0].decision_id


def test_parameters_are_versioned_and_validated() -> None:
    default = TrendFollowing()
    changed = TrendFollowing(TrendFollowingConfig(stop_atr=D(3)))
    assert default.parameters_fingerprint() != changed.parameters_fingerprint()
    path = uptrend()
    a, b = default.evaluate(context(path)), changed.evaluate(context(path))
    assert a.key != b.key and ("stop_atr", "3") in b.parameters
    with pytest.raises(ValidationError):
        TrendFollowingConfig(stop_atr=D(0))
    with pytest.raises(ValidationError):
        MeanReversionConfig(lower_percent_b=D("0.6"))
    with pytest.raises(ValidationError):
        TrendFollowingConfig(atr_period=1)
    with pytest.raises(ValidationError):
        TrendFollowingConfig.model_validate({"stop_atr": 2.0})
    with pytest.raises(TypeError):
        Breakout(TrendFollowingConfig())


# --- fusion integration ----------------------------------------------------------------


def test_fusion_risk_block_and_direction_conflict() -> None:
    path = uptrend()
    now = cutoff(path)
    agree = TrendFollowing().evaluate(context(path, fusion=assessment(as_of=now)))
    assert agree.status == "signal" and agree.fusion is not None
    against = assessment(as_of=now, direction_index=D(-30))
    conflict = TrendFollowing().evaluate(context(path, fusion=against))
    assert conflict.reason_codes == ("fusion_direction_conflict",)
    risky = assessment(
        as_of=now, status="abstained", direction_index=None, abstention=("risk_limit:market",)
    )
    assert TrendFollowing().evaluate(context(path, fusion=risky)).reason_codes == (
        "fusion_risk_block",
    )
    # Any abstention blocks, also without a risk limit and with an agreeing index: an
    # abstained assessment never acts as a pass (F4.2 smoke regression).
    for codes in (
        ("single_observation_population",),
        ("single_observation_population", "material_conflict"),
        ("insufficient_coverage",),
        ("conflicting_versions",),
    ):
        abstained = assessment(as_of=now, status="abstained", abstention=codes)
        decision = TrendFollowing().evaluate(context(path, fusion=abstained))
        assert decision.status == "abstained"
        assert decision.reason_codes == tuple(f"fusion_abstained:{c}" for c in codes)
    mixed = assessment(
        as_of=now,
        status="abstained",
        abstention=("material_conflict", "risk_limit:quality"),
    )
    assert TrendFollowing().evaluate(context(path, fusion=mixed)).reason_codes == (
        "fusion_risk_block",
    )
    expired = assessment(as_of=now - 2 * STEP, direction_index=D(-30))
    assert TrendFollowing().evaluate(context(path, fusion=expired)).fusion is None
    with pytest.raises(ValueError, match="another market"):
        TrendFollowing().evaluate(context(path, fusion=assessment(as_of=now, market="spot")))
    with pytest.raises(ValueError, match="asset"):
        TrendFollowing().evaluate(context(path, fusion=assessment(as_of=now, asset="ETH")))
    with pytest.raises(ValueError, match="horizon"):
        TrendFollowing().evaluate(context(path, fusion=assessment(as_of=now, horizon=2 * STEP)))


def test_real_fusion_report_feeds_the_strategy_context() -> None:
    path = uptrend()
    now = cutoff(path)
    evidence = standard_evidence(path, SERIES, STEP, now)
    request = FusionRequest(
        as_of=now,
        market="usd-m",
        horizon=STEP,
        universe=(UniverseMember(asset="BTC", instruments=("BTCUSDT",)),),
    )
    report = fuse(request, evidence)
    fused = report.assessment("BTC")
    decision = TrendFollowing().evaluate(context(path, evidence=evidence, fusion=fused))
    assert decision.fusion is not None and decision.fusion.status == fused.status
    # The v1 fusion abstains on one population and flags quality risk: the strategy
    # honours the risk block instead of overriding it.
    assert fused.status == "abstained" and "risk_limit:quality" in fused.abstention
    assert decision.status == "abstained" and decision.reason_codes == ("fusion_risk_block",)
    alone = TrendFollowing().evaluate(context(path, evidence=evidence))
    assert alone.status == "signal" and alone.fusion is None


# --- contract invariants -----------------------------------------------------------------


def _mutate(decision: StrategyDecision, **update: object) -> None:
    StrategyDecision.model_validate(decision.model_dump() | update)


def test_signal_contract_invariants() -> None:
    decision = signal()
    _mutate(decision)
    assert decision.references is not None
    bad = [
        {"score": D(101)},
        {"score": None},
        {"direction": "short"},
        {"valid_until": decision.as_of},
        {"valid_until": decision.as_of + timedelta(hours=1)},
        {"invalidation": ()},
        {"reason_codes": ("conditions_met", "regime_mismatch")},
        {"reason_codes": ("made_up",)},
        {"reason_codes": ()},
        {"available_at": decision.as_of - timedelta(hours=1)},
        {"available_at": decision.as_of + STEP},
        {"data_quality": "gap"},
        {"as_of": decision.as_of - STEP},
        {"references": decision.references.model_dump() | {"stop": D(1000)}},
        {"references": decision.references.model_dump() | {"estimated_risk": D("0.5")}},
        {"conditions": ()},
        {"conditions": tuple(c.model_dump() | {"satisfied": False} for c in decision.conditions)},
    ]
    for update in bad:
        with pytest.raises(ValidationError):
            _mutate(decision, **update)


def test_no_signal_and_abstention_invariants() -> None:
    no_signal = TrendFollowing().evaluate(context(oscillation(0)))
    assert no_signal.status == "no_signal"
    _mutate(no_signal)
    for update in (
        {"direction": "long"},
        {"score": D(10)},
        {"reason_codes": ("input_gap",)},
        {"reason_codes": ("conditions_met",)},
        {"conditions": tuple(c.model_dump() | {"satisfied": True} for c in no_signal.conditions)},
    ):
        with pytest.raises(ValidationError):
            _mutate(no_signal, **update)
    abstained = TrendFollowing().evaluate(context(uptrend()[:10]))
    _mutate(abstained)
    for update in (
        {"reason_codes": ("regime_mismatch",)},
        {"reason_codes": ("evidence_missing:x",)},
        {"available_at": abstained.as_of},
        {"direction": "long"},
    ):
        with pytest.raises(ValidationError):
            _mutate(abstained, **update)


def test_reason_vocabularies_are_disjoint_and_closed() -> None:
    assert not NO_SIGNAL_REASONS & ABSTENTION_REASONS
    assert "conditions_met" in REASON_CODES - NO_SIGNAL_REASONS - ABSTENTION_REASONS
    with pytest.raises(ValidationError):
        _mutate(signal(), reason_codes=("conditions_met:",))


# --- composition, registry and conflicts ---------------------------------------------


def test_rule_composition() -> None:
    a = Check("a", True, "ok")
    b = Check("b", False, "no", "regime_mismatch")
    c = Check("c", False, "optional", "inside_bands", required=False)
    outcome = all_of(a, b, c)
    assert not outcome.met and outcome.reasons == ("regime_mismatch",)
    assert [item.name for item in outcome.conditions] == ["a", "b", "c"]
    assert all_of(a, c).met
    either = any_of("either", "conditions_not_met", a, b)
    assert either.satisfied and "a=True" in either.detail
    with pytest.raises(ValueError):
        all_of(a, a)
    with pytest.raises(ValueError):
        all_of()


def test_registry_order_uniqueness_and_fingerprint() -> None:
    registry = default_registry()
    assert [d.name for d in registry.definitions()] == [
        "breakout",
        "trend-following",
        "mean-reversion",
        "momentum",
    ]
    assert registry.fingerprint() == default_registry().fingerprint()
    with pytest.raises(ValueError, match="already registered"):
        registry.register(TrendFollowing())
    with pytest.raises(KeyError):
        registry.get("trend-following", "2")
    custom = StrategyRegistry([TrendFollowing(TrendFollowingConfig(stop_atr=D(3)))])
    assert custom.fingerprint() != StrategyRegistry([TrendFollowing()]).fingerprint()


def test_conflict_resolution_policies() -> None:
    registry = default_registry()
    path = uptrend()
    long_trend = TrendFollowing().evaluate(context(path))
    long_momentum = MomentumStrategy().evaluate(context(path))
    consensus = resolve(registry, [long_momentum, long_trend])
    assert consensus.status == "selected" and consensus.reason == "consensus"
    assert consensus.strategy == "trend-following@1"
    # A short from another strategy at the same cutoff and series.
    short = StrategyDecision.model_validate(
        long_momentum.model_dump()
        | {
            "direction": "short",
            "references": short_references(159),
        }
    )
    assert resolve(registry, [long_trend, short]).reason == "opposing_directions"
    priority = resolve(registry, [long_trend, short], ConflictPolicy(mode="priority"))
    assert priority.status == "selected" and priority.direction == "long"
    assert priority.reason == "priority_override"
    tie_registry = StrategyRegistry([TrendFollowing()])
    tie = short.model_copy(update={"strategy": "trend-following"})
    tied = resolve(tie_registry, [long_trend, tie], ConflictPolicy(mode="priority"))
    assert tied.status == "conflict" and tied.reason == "priority_tie"
    none = resolve(registry, [MeanReversion().evaluate(context(path))])
    assert none.status == "no_signal" and none.selected is None
    other = TrendFollowing().evaluate(context(uptrend(61)))
    with pytest.raises(ValueError, match="share"):
        resolve(registry, [long_trend, other])
    with pytest.raises(ValueError, match="duplicate"):
        resolve(registry, [long_trend, long_trend])


# --- signal life cycle ------------------------------------------------------------------


def _at(n: int) -> StrategyDecision:
    path = uptrend(n)
    return TrendFollowing().evaluate(context(path))


def test_cycle_open_duplicate_repeat_and_expire() -> None:
    first, second = _at(60), _at(61)
    cycle, events = SignalCycle().apply(first)
    assert [e.kind for e in events] == ["opened"]
    same, events = cycle.apply(first)
    assert same is cycle and [e.kind for e in events] == ["duplicate"]
    cycle, events = cycle.apply(second)
    assert [e.kind for e in events] == ["repeated"]
    assert cycle.active(first.key) is not None
    assert cycle.active(first.key).decision == first  # type: ignore[union-attr]
    later = _at(65)
    cycle, events = cycle.apply(later)
    assert [e.kind for e in events] == ["expired", "opened"]
    assert events[0].at == first.valid_until
    with pytest.raises(ValueError, match="increasing"):
        cycle.apply(_at(63))


def test_cycle_reverse_keep_ignore_and_invalidate() -> None:
    long = _at(60)
    cycle, _ = SignalCycle().apply(long)
    path = uptrend(61)
    trend, momentum, _ = standard_evidence(path, SERIES, STEP, cutoff(path))
    no_signal = TrendFollowing().evaluate(
        context(path, evidence=(_restate(trend, "range"), momentum))
    )
    assert no_signal.status == "no_signal"
    kept, events = cycle.apply(no_signal)
    assert [e.kind for e in events] == ["kept"]
    assert SignalCycle().apply(no_signal)[1][0].kind == "ignored"
    short = StrategyDecision.model_validate(
        _at(61).model_dump()
        | {
            "direction": "short",
            "references": short_references(160),
        }
    )
    reversed_cycle, events = cycle.apply(short)
    assert [e.kind for e in events] == ["reversed", "opened"]
    assert reversed_cycle.active(long.key).decision == short  # type: ignore[union-attr]
    assert long.references is not None and long.bars is not None
    crash = bars([100 + i for i in range(60)] + [100])[-1]
    invalidated, events = cycle.observe(SERIES, crash)
    assert [e.kind for e in events] == ["invalidated"]
    assert invalidated.active(long.key) is None
    old = uptrend()[-1]
    assert cycle.observe(SERIES, old)[1] == ()
    assert invalidated.observe(SERIES, crash)[1] == ()
    assert cycle.observe(OTHER, crash)[1] == ()
    replay, _ = SignalCycle().run([long, no_signal])
    assert replay == kept


# --- review regressions (F4.1 independent review) --------------------------------------


def test_lagged_evidence_is_not_read_as_current() -> None:
    # B1: breakout evidence of the breakout bar, read one bar later after a failure.
    breakout = breakout_path()
    published = standard_evidence(breakout, SERIES, STEP, cutoff(breakout))
    path = breakout_path([100])
    lagged = Breakout().evaluate(context(path, evidence=published))
    assert lagged.status == "abstained"
    assert lagged.reason_codes == ("evidence_stale:breakout-retest-pivots/lagged",)
    assert Breakout().evaluate(context(path)).reason_codes == ("failed_breakout",)


def test_breakout_requires_close_beyond_level_and_names_retest() -> None:
    path = breakout_path()
    evidence = standard_evidence(path, SERIES, STEP, cutoff(path))
    level = evidence[2].measurement("up_level")
    measurements = tuple(
        m.model_dump() | {"value": path[-1].close + 1} if m.name == "up_level" else m.model_dump()
        for m in evidence[2].measurements
    )
    moved = MarketEvidence.model_validate(evidence[2].model_dump() | {"measurements": measurements})
    assert level < path[-1].close
    decision = Breakout().evaluate(context(path, evidence=(moved,)))
    assert decision.reason_codes == ("breakout_not_beyond_level",)
    retest = _restate(evidence[2], "retest_up")
    assert Breakout().evaluate(context(path, evidence=(retest,))).reason_codes == (
        "retest_not_accepted",
    )


def test_abstention_without_inputs_from_any_venue_is_ignored() -> None:
    path = uptrend()
    trend, momentum, _ = standard_evidence(path, SERIES, STEP, cutoff(path))
    empty = classify_trend((), OTHER, STEP, cutoff(path))
    assert empty.inputs == () and empty.quality == "unavailable"
    decision = TrendFollowing().evaluate(context(path, evidence=(trend, empty, momentum)))
    assert decision.status == "signal"


def test_cycle_expiry_is_per_key() -> None:
    trend_signal = _at(60)
    momentum_old = MomentumStrategy().evaluate(context(uptrend(60)))
    momentum_new = MomentumStrategy().evaluate(context(uptrend(61)))
    cycle, _ = SignalCycle().run([trend_signal, momentum_old])
    # A later decision of another key must not expire this key early.
    later, _ = cycle.apply(_at(70))
    _, events = later.apply(momentum_new)
    assert [e.kind for e in events] == ["repeated"]


def test_parameters_fingerprint_must_match_parameters() -> None:
    decision = signal()
    with pytest.raises(ValidationError, match="fingerprint"):
        _mutate(decision, parameters=(("atr_period", "20"),))
