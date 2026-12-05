"""Synthetic controlled sequences for the F3.1 regime classifiers."""

import math
from datetime import UTC, datetime, timedelta
from decimal import Decimal as D
from itertools import pairwise

import pytest
from pydantic import ValidationError

from quantcore.intelligence.engine import Finding, classify
from quantcore.intelligence.evidence import EvidenceInput, MarketEvidence
from quantcore.intelligence.regime_levels import (
    LevelsConfig,
    classify_breakout,
    classify_divergence,
    classify_levels,
    confirmed_pivots,
)
from quantcore.intelligence.regime_mtf import combine_trends
from quantcore.intelligence.regime_trend import (
    TREND,
    MomentumConfig,
    TrendConfig,
    classify_momentum,
    classify_trend,
)
from quantcore.intelligence.regime_volatility import VolatilityConfig, classify_volatility
from quantcore.intelligence.segment import visible_segment
from quantcore.intelligence.sensitivity import threshold_sensitivity
from quantcore.quantitative.contracts import SeriesId
from quantcore.quantitative.indicator_types import IndicatorBar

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


def bars(
    closes: list[D] | list[int],
    *,
    spread: D = D("0.5"),
    step: timedelta = STEP,
    delay: timedelta = timedelta(0),
    series: str = "s",
) -> tuple[IndicatorBar, ...]:
    result = []
    previous = D(closes[0])
    for index, raw in enumerate(closes):
        close = D(raw)
        end = START + (index + 1) * step
        result.append(
            IndicatorBar(
                open_at=START + index * step,
                end_at=end,
                available_at=end + delay,
                open=previous,
                high=max(previous, close) + spread,
                low=min(previous, close) - spread,
                close=close,
                base_volume=D(1),
                reference=f"{series}-{index}",
            )
        )
        previous = close
    return tuple(result)


def cutoff(path: tuple[IndicatorBar, ...]) -> datetime:
    return path[-1].available_at


RISING = [100 + i for i in range(60)]
FALLING = [200 - i for i in range(60)]
FLAT = [D(100) + D(round(3 * math.sin(i), 2)).quantize(D("0.01")) for i in range(60)]


# --- contract and segment -------------------------------------------------------------


def _evidence(**changes: object) -> dict[str, object]:
    path = bars(RISING[:5])
    base: dict[str, object] = {
        "family": "trend",
        "method": "m",
        "method_version": "1",
        "instrument": "BTCUSDT",
        "market": "usd-m",
        "horizon": STEP,
        "as_of": cutoff(path),
        "available_at": cutoff(path),
        "valid_until": cutoff(path) + STEP,
        "inputs": (
            EvidenceInput(
                series=SERIES,
                step=STEP,
                window_start=path[0].open_at,
                window_end=path[-1].end_at,
                available_at=path[-1].available_at,
                count=5,
            ),
        ),
        "parameters": (),
        "quality": "valid",
        "state": "uptrend",
        "strength": D(30),
        "references": ("s-0",),
        "explanation": "test",
    }
    return {**base, **changes}


def test_evidence_contract_enforces_validity_and_abstention() -> None:
    MarketEvidence.model_validate(_evidence())
    for changes in (
        {"state": "unknown"},
        {"references": ()},
        {"valid_until": None},
        {"strength": D(101)},
        {"margin": D(-1)},
        {"contradictions": ("a", "a")},
        {"as_of": START + STEP},
        {"available_at": START},
        {"quality": "gap"},
    ):
        with pytest.raises(ValidationError):
            MarketEvidence.model_validate(_evidence(**changes))
    MarketEvidence.model_validate(
        _evidence(
            quality="gap",
            state="unknown",
            strength=None,
            available_at=None,
            valid_until=None,
        )
    )


def test_segment_excludes_unavailable_bars_and_detects_gaps_and_staleness() -> None:
    path = bars(RISING[:10])
    late = path[:5] + (path[5].model_copy(update={"available_at": path[9].end_at + STEP}),)
    segment = visible_segment(
        late + path[6:], SERIES, STEP, path[9].end_at, required=3, stale_after=1
    )
    assert segment.quality == "valid" and segment.truncated_by_gap
    assert [bar.reference for bar in segment.bars] == ["s-6", "s-7", "s-8", "s-9"]
    short = visible_segment(
        late + path[6:8], SERIES, STEP, path[7].end_at, required=3, stale_after=1
    )
    assert short.quality == "gap"
    stale = visible_segment(path, SERIES, STEP, path[-1].end_at + STEP, required=3, stale_after=1)
    assert stale.quality == "stale"
    with pytest.raises(ValueError, match="after the cutoff"):
        visible_segment(path, SERIES, STEP, path[5].end_at, required=1, stale_after=1)
    with pytest.raises(ValueError, match="ordered"):
        visible_segment(path[1:2] + path[:1], SERIES, STEP, cutoff(path), required=1, stale_after=1)
    with pytest.raises(ValueError, match="cadence"):
        visible_segment(path, SERIES, 2 * STEP, cutoff(path), required=1, stale_after=1)


def test_unavailable_input_abstains() -> None:
    path = bars(RISING[:1], delay=timedelta(seconds=5))
    result = classify_trend(path, SERIES, STEP, path[0].end_at)
    assert (result.quality, result.state, result.inputs) == ("unavailable", "unknown", ())


# --- trend and momentum ---------------------------------------------------------------


@pytest.mark.parametrize(
    ("closes", "state"), [(RISING, "uptrend"), (FALLING, "downtrend"), (FLAT, "range")]
)
def test_trend_controlled_sequences(closes: list[int], state: str) -> None:
    path = bars(closes)
    result = classify_trend(path, SERIES, STEP, cutoff(path))
    assert result.quality == "valid" and result.state == state
    assert result.available_at == cutoff(path) and result.valid_until == cutoff(path) + 2 * STEP
    assert result.references[-1] == "s-59" and result.contradictions == ()
    assert result.margin is not None and result.margin >= 0


def test_trend_warm_up_and_conflicting_rules() -> None:
    path = bars(RISING[:27])
    assert classify_trend(path, SERIES, STEP, cutoff(path)).quality == "warm_up"
    path = bars(RISING[:40] + [139 - i % 2 * 2 for i in range(20)])
    result = classify_trend(path, SERIES, STEP, cutoff(path))
    assert result.state == "transition"
    assert "adx_trend_vs_efficiency_range" in result.contradictions


def test_trend_regime_change_passes_through_transition_with_lag() -> None:
    path = bars(RISING[:40] + [139 - i for i in range(1, 41)])
    states = [
        classify_trend(path[: i + 1], SERIES, STEP, path[i].available_at).state
        for i in range(len(path))
    ]
    first_valid = next(i for i, state in enumerate(states) if state != "unknown")
    assert first_valid == TrendConfig().required - 1
    assert set(states[first_valid:40]) == {"uptrend"}
    first_down = states.index("downtrend")
    assert first_down > 40 and "transition" in states[40:first_down]
    assert set(states[first_down:]) == {"downtrend"}
    assert all({left, right} != {"uptrend", "downtrend"} for left, right in pairwise(states))


def test_undeclared_state_is_rejected_before_publication() -> None:
    path = bars(RISING)
    segment = visible_segment(path, SERIES, STEP, cutoff(path), required=1, stale_after=2)
    with pytest.raises(RuntimeError, match="undeclared state"):
        classify(segment, TREND, TrendConfig(), lambda _: Finding("bullish", "x", {}))


def test_trend_flat_prices_are_a_domain_abstention() -> None:
    path = bars([100] * 40, spread=D(0))
    result = classify_trend(path, SERIES, STEP, cutoff(path))
    assert (result.quality, result.state) == ("domain", "unknown")


def test_trend_has_no_look_ahead_and_replays_deterministically() -> None:
    path = bars(RISING[:40] + FALLING[:20])
    at = path[40].end_at
    late = path[40].model_copy(update={"available_at": path[-1].end_at})
    past_only = classify_trend(path[:40], SERIES, STEP, at)
    with_late_bar = classify_trend(path[:40] + (late,), SERIES, STEP, at)
    other_future = bars(RISING[:40] + RISING[40:])[:40]
    assert past_only.fingerprint() == with_late_bar.fingerprint()
    assert classify_trend(other_future, SERIES, STEP, at).fingerprint() == past_only.fingerprint()
    assert classify_trend(path[:41], SERIES, STEP, at).fingerprint() != past_only.fingerprint()


@pytest.mark.parametrize(
    ("closes", "state"),
    [(RISING[:20], "positive"), (FALLING[:20], "negative"), (FLAT[:20], "neutral")],
)
def test_momentum_controlled_sequences(closes: list[int], state: str) -> None:
    path = bars(closes)
    assert classify_momentum(path, SERIES, STEP, cutoff(path)).state == state


def test_momentum_conflict_is_explicit() -> None:
    path = bars([100 + i for i in range(15)] + [113, 112])
    result = classify_momentum(path, SERIES, STEP, cutoff(path), MomentumConfig(roc_period=1))
    assert result.state == "transition"
    assert result.contradictions == ("rsi_vs_rate_of_change",)


# --- volatility -----------------------------------------------------------------------


def _zigzag(amplitudes: list[int]) -> list[D]:
    return [D(1000) + (amplitude if index % 2 else 0) for index, amplitude in enumerate(amplitudes)]


def test_volatility_rank_detects_high_and_low_without_future_values() -> None:
    config = VolatilityConfig(atr_period=3, history=20, min_history=10, transition_lag=1)
    calm_then_wild = bars(_zigzag([1] * 30 + [40] * 3))
    high = classify_volatility(calm_then_wild, SERIES, STEP, cutoff(calm_then_wild), config)
    assert high.state == "high" and high.measurement("rank") == 1
    wild_then_calm = bars(_zigzag([40] * 30 + [1] * 3))
    low = classify_volatility(wild_then_calm, SERIES, STEP, cutoff(wild_then_calm), config)
    assert low.state == "low"
    short = bars(_zigzag([1] * 10))
    assert classify_volatility(short, SERIES, STEP, cutoff(short), config).quality == "warm_up"
    # A later bar that is not yet available cannot change the rank at the cutoff.
    late = bars(_zigzag([1] * 30 + [40] * 4))
    hidden = late[:-1] + (late[-1].model_copy(update={"available_at": cutoff(late) + STEP}),)
    replay = classify_volatility(hidden, SERIES, STEP, cutoff(late), config)
    assert replay.state == high.state and replay.measurement("rank") == high.measurement("rank")


def test_volatility_band_change_is_a_transition() -> None:
    config = VolatilityConfig(atr_period=3, history=20, min_history=10, transition_lag=3)
    cases = {
        "transition": [1] * 30 + [40] * 3,  # normal three bars earlier, high now
        "high": [1] * 30 + [40] * 10,  # high both now and three bars earlier
        "normal": [1] * 36,
    }
    for state, amplitudes in cases.items():
        path = bars(_zigzag(amplitudes))
        result = classify_volatility(path, SERIES, STEP, cutoff(path), config)
        assert result.state == state
    cooling = bars(_zigzag([1] * 20 + [40] * 20))
    result = classify_volatility(cooling, SERIES, STEP, cutoff(cooling), config)
    assert result.state == "transition"
    assert result.measurement("previous_rank") >= config.high_rank > result.measurement("rank")
    assert "band high 3 bars earlier" in result.explanation
    # The lagged rank needs its own full history before any state is published.
    short = bars(_zigzag([1] * 16))
    assert classify_volatility(short, SERIES, STEP, cutoff(short), config).quality == "warm_up"


# --- levels, breakout and divergence --------------------------------------------------

PEAK = [100, 102, 104, 106, 110, 106, 104, 102, 101, 100, 102, 104]


def test_pivot_is_unknown_until_its_confirmation_bar_is_available() -> None:
    path = bars(PEAK)
    pivots = confirmed_pivots(path, 3)
    high = next(pivot for pivot in pivots if pivot.kind == "high")
    assert (high.index, high.confirmed_index) == (4, 7)
    config = LevelsConfig(pivot_span=3)
    before = classify_levels(path[:7], SERIES, STEP, path[6].available_at, config)
    after = classify_levels(path[:8], SERIES, STEP, path[7].available_at, config)
    assert before.state == "no_levels"
    assert after.state == "partial_levels"
    assert after.measurement("nearest_resistance") == D("110.5")
    delayed = bars(PEAK, delay=timedelta(seconds=30))
    pending = classify_levels(delayed[:8], SERIES, STEP, delayed[7].end_at, config)
    assert pending.state == "no_levels"


def test_breakout_retest_and_failure_sequence() -> None:
    config = LevelsConfig(pivot_span=3, tolerance=D(0))
    base = PEAK[:9]
    cases = {
        "breakout_up": base + [112],
        "retest_up": base + [112, 110, 111],
        "failed_breakout_up": base + [112, 108],
    }
    for state, closes in cases.items():
        path = bars(closes, spread=D(0))
        assert classify_breakout(path, SERIES, STEP, cutoff(path), config).state == state
    quiet = bars(base, spread=D(0))
    assert classify_breakout(quiet, SERIES, STEP, cutoff(quiet), config).state == "no_breakout"
    flat = bars([100] * 9, spread=D(0))
    assert classify_breakout(flat, SERIES, STEP, cutoff(flat), config).quality == "insufficient"


def test_breakout_mirror_below_a_confirmed_support() -> None:
    config = LevelsConfig(pivot_span=3, tolerance=D(0))
    trough = [300 - close for close in PEAK[:9]]
    cases = {
        "breakout_down": [188],
        "retest_down": [188, 190, 189],
        "failed_breakout_down": [188, 192],
    }
    for state, tail in cases.items():
        path = bars(trough + tail, spread=D(0))
        assert classify_breakout(path, SERIES, STEP, cutoff(path), config).state == state


def test_bearish_divergence_uses_confirmed_pivots_only() -> None:
    climb = [100 + 3 * i for i in range(16)]  # strong rise into first peak at 145
    second = [140, 136, 134, 138, 142, 146, 147, 147.5, 148]
    after = [144, 142, 140, 139]
    path = bars([D(str(v)) for v in climb + second + after], spread=D(0))
    config = LevelsConfig(pivot_span=3, rsi_period=5)
    result = classify_divergence(path, SERIES, STEP, cutoff(path), config)
    assert result.state == "bearish"
    assert result.measurement("high_price_change") > 0 > result.measurement("high_rsi_change")
    early = classify_divergence(path[:-2], SERIES, STEP, path[-3].available_at, config)
    assert early.state != "bearish"
    # The price mirror swaps highs and lows and maps RSI to 100 - RSI.
    mirror = bars([D(400) - D(str(v)) for v in climb + second + after], spread=D(0))
    bullish = classify_divergence(mirror, SERIES, STEP, cutoff(mirror), config)
    assert bullish.state == "bullish"
    assert bullish.measurement("low_price_change") < 0 < bullish.measurement("low_rsi_change")


# --- multi-timeframe and sensitivity --------------------------------------------------


def _trend_at(closes: list[int], step: timedelta, at: datetime) -> MarketEvidence:
    path = bars(closes, step=step)
    return classify_trend(path, SERIES, step, at)


def test_multi_timeframe_alignment_conflict_and_abstention() -> None:
    at = START + 60 * 5 * STEP
    fast_up = _trend_at([100 + i for i in range(300)], STEP, at)
    slow_up = _trend_at(RISING, 5 * STEP, at)
    slow_down = _trend_at(FALLING, 5 * STEP, at)
    aligned = combine_trends([slow_up, fast_up], at)
    assert aligned.state == "aligned_up" and len(aligned.inputs) == 2
    assert aligned.valid_until == min(fast_up.valid_until, slow_up.valid_until)  # type: ignore[type-var]
    mixed = combine_trends([fast_up, slow_down], at)
    assert mixed.state == "mixed"
    assert mixed.contradictions[0] == "uptrend_vs_downtrend_across_horizons"
    stale = combine_trends([fast_up, slow_up], at + 2 * STEP)
    assert (stale.quality, stale.state) == ("insufficient", "unknown")
    with pytest.raises(ValueError, match="once"):
        combine_trends([fast_up, fast_up], at)
    with pytest.raises(ValueError, match="at least two"):
        combine_trends([fast_up], at)
    with pytest.raises(ValueError, match="method versions"):
        combine_trends([fast_up, slow_up.model_copy(update={"method_version": "2"})], at)


def test_threshold_sensitivity_records_state_changes_and_invalid_configs() -> None:
    path = bars(RISING[:40] + [139 - i % 2 * 2 for i in range(20)])
    report = threshold_sensitivity(
        lambda config: classify_trend(path, SERIES, STEP, cutoff(path), config),
        TrendConfig(),
        {"adx_trend": [D(20), D(30), D(90)], "efficiency_trend": [D("0.05"), D(2)]},
    )
    assert report.base_state == "transition"
    assert [point.state for point in report.points][-1] is None
    assert D(0) <= report.stability <= D(1)
    with pytest.raises(ValueError, match="unknown configuration"):
        threshold_sensitivity(
            lambda c: classify_trend(path, SERIES, STEP, cutoff(path), c), TrendConfig(), {"x": [1]}
        )
