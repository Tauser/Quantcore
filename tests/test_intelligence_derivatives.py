"""F3.3 derivatives intelligence on labelled synthetic observations."""

from datetime import UTC, datetime, timedelta
from decimal import Decimal

import pytest

from quantcore.domain.futures import (
    FundingRate,
    FuturesCandle,
    FuturesData,
    FuturesObservation,
    IndexPrice,
    Liquidation,
    LongShortRatio,
    MarkPrice,
    OpenInterest,
    PerpetualInstrument,
)
from quantcore.intelligence.derivatives_positioning import (
    DIVERGENCE,
    EXTREME,
    FUNDING,
    LEVERAGE,
    POSITIONING,
    PREMIUM,
    SHIFT,
    DivergenceConfig,
    ExtremeConfig,
    FundingConfig,
    LeverageConfig,
    ShiftConfig,
    classify_extreme,
    classify_funding,
    classify_leverage_proxy,
    classify_positioning,
    classify_premium,
    classify_price_oi,
    classify_shift,
)
from quantcore.intelligence.derivatives_stress import (
    FRAGILITY,
    SQUEEZE,
    FragilityConfig,
    SqueezeConfig,
    classify_fragility,
    classify_squeeze,
    expiry_evidence,
)
from quantcore.intelligence.derivatives_window import (
    LiquidationWindow,
    Metric,
    MetricWindow,
    liquidation_window,
    metric_window,
    stream_coverage,
)
from quantcore.intelligence.evidence import overlapping_evidence
from quantcore.intelligence.flow_external import classify_liquidations
from quantcore.quantitative.derivatives_liquidations import observed_liquidations

pytestmark = pytest.mark.synthetic
_T0 = datetime(2026, 1, 1, tzinfo=UTC)
_STEP = timedelta(minutes=5)
_LAG = timedelta(seconds=2)
_BTC = PerpetualInstrument(
    symbol="BTCUSDT", base_asset="BTC", quote_asset="USDT", margin_asset="USDT"
)
_ETH = PerpetualInstrument(
    symbol="ETHUSDT", base_asset="ETH", quote_asset="USDT", margin_asset="USDT"
)


def _obs(
    data: FuturesData,
    event: datetime,
    *,
    lag: timedelta = _LAG,
    instrument: PerpetualInstrument = _BTC,
    status: str = "qualified",
) -> FuturesObservation:
    stream = isinstance(data, (MarkPrice, IndexPrice, Liquidation)) or (
        isinstance(data, FundingRate) and data.state == "announced"
    )
    qualified = status == "qualified"
    return FuturesObservation(
        instrument=instrument,
        transport="websocket" if stream else "rest",
        resource=f"synthetic:{data.kind}",
        event_at=event,
        published_at=event if stream else None,
        collected_at=event,
        processed_at=event,
        temporal_status="qualified" if qualified else "clock_unqualified",
        available_at=event if qualified else None,
        committed_at=event + lag if qualified else None,
        data=data,
    )


def _at(index: int, step: timedelta = _STEP) -> datetime:
    return _T0 + step * index


def _oi(values: list[str]) -> list[FuturesObservation]:
    return [
        _obs(OpenInterest(period="5m", base_quantity=Decimal(v)), _at(i + 1))
        for i, v in enumerate(values)
    ]


def _candles(closes: list[str], volume: str = "1000") -> list[FuturesObservation]:
    rows = []
    for i, close in enumerate(closes):
        price = Decimal(close)
        data = FuturesCandle(
            interval="5m",
            open_at=_at(i),
            end_at=_at(i + 1),
            open=price,
            high=price,
            low=price,
            close=price,
            base_volume=Decimal(1),
            quote_volume=Decimal(volume),
            final=True,
        )
        rows.append(_obs(data, _at(i + 1)))
    return rows


def _funding_latest(rates: list[str], every: int = 1) -> list[FuturesObservation]:
    rows = []
    for i, rate in enumerate(rates):
        moment = _at(i * every + 1)
        rows.append(
            _obs(FundingRate(state="announced", effective_at=_at(1000), rate=Decimal(rate)), moment)
        )
    return rows


def _ratio(population: str, values: list[str]) -> list[FuturesObservation]:
    rows = []
    for i, value in enumerate(values):
        long = Decimal(value)
        rows.append(
            _obs(
                LongShortRatio(
                    population=population,  # type: ignore[arg-type]
                    period="5m",
                    ratio=long / (1 - long),
                    long_fraction=long,
                    short_fraction=1 - long,
                ),
                _at(i + 1),
            )
        )
    return rows


def _window(
    rows: list[FuturesObservation],
    metric: Metric,
    count: int,
    *,
    required: int | None = None,
    mode: str = "event",
    lag: timedelta = _LAG,
) -> MetricWindow:
    return metric_window(
        rows,
        metric=metric,
        start=_T0,
        step=_STEP,
        as_of=_at(count) + lag,
        required=required or count,
        resolution=None if metric.startswith(("funding", "mark", "index")) else "5m",
        mode=mode,  # type: ignore[arg-type]
        max_age=_STEP * 3 if mode == "latest" else None,
    )


def _liq(side: str, base: str, event: datetime, price: str = "100") -> FuturesObservation:
    amount = Decimal(base)
    return _obs(
        Liquidation(
            order_side=side,  # type: ignore[arg-type]
            order_type="LIMIT",
            time_in_force="IOC",
            order_status="FILLED",
            base_quantity=amount,
            order_price=Decimal(price),
            average_price=Decimal(price),
            last_filled_base=amount,
            filled_base=amount,
        ),
        event,
        lag=timedelta(seconds=1),
    )


# ---------------------------------------------------------------- windows


def test_event_window_deduplicates_and_ignores_future_and_unqualified_rows() -> None:
    rows = _oi(["10", "11", "12"])
    rows.append(rows[1].model_copy(update={"committed_at": _at(2) + _LAG * 2}))
    rows.append(_obs(OpenInterest(period="5m", base_quantity=Decimal(99)), _at(4)))
    rows.append(
        _obs(OpenInterest(period="5m", base_quantity=Decimal(50)), _at(3), status="unqualified")
    )
    rows.append(_obs(OpenInterest(base_quantity=Decimal(70)), _at(3)))  # snapshot: other series
    window = _window(rows, "open_interest", 3)
    assert window.quality == "valid"
    assert window.values == (Decimal(10), Decimal(11), Decimal(12))
    assert window.duplicates == 1 and window.series.unit == "BTC"
    assert window.evidence_input().count == 3


def test_conflicting_values_make_the_window_insufficient() -> None:
    rows = _oi(["10", "11", "12"])
    rows.append(_obs(OpenInterest(period="5m", base_quantity=Decimal(13)), _at(2)))
    window = _window(rows, "open_interest", 3)
    assert window.quality == "insufficient" and window.conflicts == 1
    evidence = classify_price_oi(_window(_candles(["1"] * 3), "close", 3), window)
    assert evidence.state == "unknown" and "conflicting" in evidence.explanation


def test_missing_points_are_not_imputed_and_cut_the_run() -> None:
    rows = _oi(["10", "11", "12", "13", "14"])
    del rows[1]
    window = _window(rows, "open_interest", 5, required=4)
    assert window.quality == "gap" and window.missing == 1
    assert window.values == (Decimal(12), Decimal(13), Decimal(14))


def test_silent_feed_becomes_stale_and_abstains() -> None:
    rows = _oi(["10", "11", "12"])
    window = metric_window(
        rows,
        metric="open_interest",
        start=_T0,
        step=_STEP,
        as_of=_at(6),
        required=3,
        resolution="5m",
    )
    assert window.quality == "stale"
    evidence = classify_extreme(window, ExtremeConfig(history=2, min_history=2))
    assert evidence.quality == "stale" and evidence.valid_until is None


def test_tolerance_absorbs_millisecond_jitter_only() -> None:
    step = timedelta(hours=8)
    rows = [
        _obs(FundingRate(state="applied", effective_at=t, rate=Decimal("0.0001")), t)
        for t in (_T0 + step, _T0 + step * 2 + timedelta(milliseconds=1))
    ]
    exact = metric_window(
        rows,
        metric="funding_applied",
        start=_T0,
        step=step,
        as_of=_T0 + step * 2 + _LAG * 2,
        required=2,
    )
    jitter = metric_window(
        rows,
        metric="funding_applied",
        start=_T0,
        step=step,
        as_of=_T0 + step * 2 + _LAG * 2,
        required=2,
        tolerance=timedelta(milliseconds=5),
    )
    assert exact.quality == "warm_up" and exact.missing == 1
    assert jitter.quality == "valid" and jitter.points[-1].at == _T0 + step * 2
    assert jitter.evidence_input().available_at >= jitter.points[-1].event_at


def test_latest_mode_respects_max_age() -> None:
    rows = _funding_latest(["0.0001", "0.0002"], every=3)  # events at steps 1 and 4
    window = _window(rows, "funding_announced", 7, required=4, mode="latest")
    assert window.quality == "valid"
    assert [p.event_at for p in window.points][-1] == _at(4)
    aged = metric_window(
        rows,
        metric="funding_announced",
        start=_T0,
        step=_STEP,
        as_of=_at(9),
        required=1,
        mode="latest",
        max_age=_STEP * 2,
    )
    assert aged.quality == "stale"


def test_windows_reject_mixed_instruments_and_bad_parameters() -> None:
    rows = _oi(["1"]) + [
        _obs(OpenInterest(period="5m", base_quantity=Decimal(1)), _at(2), instrument=_ETH)
    ]
    with pytest.raises(ValueError, match="mix instruments"):
        _window(rows, "open_interest", 2)
    with pytest.raises(ValueError, match="resolution"):
        metric_window(
            rows[:1], metric="open_interest", start=_T0, step=_STEP, as_of=_at(1), required=1
        )
    with pytest.raises(ValueError, match="max_age"):
        metric_window(
            rows[:1],
            metric="funding_announced",
            start=_T0,
            step=_STEP,
            as_of=_at(1),
            required=1,
            mode="latest",
        )


def test_liquidation_buckets_distinguish_silence_from_no_coverage() -> None:
    step = timedelta(minutes=1)
    rows = [
        _liq("SELL", "2", _T0 + timedelta(seconds=30)),
        _liq("SELL", "2", _T0 + timedelta(seconds=30)),  # duplicate delivery
        _liq("BUY", "1", _T0 + timedelta(seconds=150)),
    ]
    covered = liquidation_window(
        rows,
        instrument="BTCUSDT",
        start=_T0,
        step=step,
        as_of=_T0 + step * 4,
        coverage=((_T0, _T0 + step * 4, _T0 + step * 4),),
        required=4,
    )
    assert covered.quality == "valid" and covered.duplicates == 1
    assert [b.long_base for b in covered.buckets] == [2, 0, 0, 0]
    assert [b.short_base for b in covered.buckets] == [0, 0, 1, 0]
    assert covered.buckets[1].count == 0  # observed silence inside coverage
    partial = liquidation_window(
        rows,
        instrument="BTCUSDT",
        start=_T0,
        step=step,
        as_of=_T0 + step * 4,
        coverage=((_T0, _T0 + step, _T0 + step), (_T0 + step * 2, _T0 + step * 4, _T0 + step * 4)),
        required=3,
    )
    assert partial.quality == "gap" and partial.missing == 1 and len(partial.buckets) == 2


def test_stream_coverage_splits_on_gaps_and_pulls_back_by_lag() -> None:
    times = [_T0 + timedelta(seconds=s) for s in (*range(0, 10), *range(20, 30))]
    rows = [_obs(MarkPrice(price=Decimal(1)), t) for t in times]
    rows = [r.model_copy(update={"resource": "x@markPrice@1s"}) for r in rows]
    spans = stream_coverage(
        rows,
        resource="x@markPrice@1s",
        as_of=_T0 + timedelta(minutes=1),
        max_gap=timedelta(seconds=2),
        lag=timedelta(seconds=2),
    )
    assert spans == (
        (_T0, _T0 + timedelta(seconds=7), _T0 + timedelta(seconds=11)),
        (_T0 + timedelta(seconds=20), _T0 + timedelta(seconds=27), _T0 + timedelta(seconds=31)),
    )


# ---------------------------------------------------------------- positioning


@pytest.mark.parametrize(
    ("rate", "state"),
    [
        ("0.002", "longs_pay_extreme"),
        ("0.0005", "longs_pay_elevated"),
        ("0.0001", "baseline"),
        ("-0.0001", "shorts_pay"),
        ("-0.001", "shorts_pay_extreme"),
    ],
)
def test_funding_bands(rate: str, state: str) -> None:
    window = _window(
        _funding_latest(["0.0001", "0.0001", rate]), "funding_announced", 3, mode="latest"
    )
    evidence = classify_funding(window)
    assert evidence.state == state and evidence.method == FUNDING.name
    assert evidence.nature == "estimated" and "research_only" in evidence.explanation
    assert evidence.measurement("consecutive_sign") >= 1


def test_funding_window_must_meet_configured_requirement() -> None:
    window = _window(_funding_latest(["0.0001"]), "funding_announced", 1, mode="latest")
    with pytest.raises(ValueError, match="requirement"):
        classify_funding(window, FundingConfig(required=3))


def _stream(kind: type[MarkPrice] | type[IndexPrice], prices: list[str]) -> MetricWindow:
    step = timedelta(seconds=1)
    rows = [_obs(kind(price=Decimal(p)), _at(i + 1, step)) for i, p in enumerate(prices)]
    metric: Metric = "mark_price" if kind is MarkPrice else "index_price"
    return metric_window(
        rows,
        metric=metric,
        start=_T0,
        step=step,
        as_of=_at(len(prices), step) + _LAG,
        required=len(prices),
        mode="latest",
        max_age=step,
    )


@pytest.mark.parametrize(
    ("mark", "state"), [("100.1", "premium"), ("99.9", "discount"), ("100.01", "at_par")]
)
def test_premium_states(mark: str, state: str) -> None:
    evidence = classify_premium(
        _stream(MarkPrice, ["100", mark]), _stream(IndexPrice, ["100", "100"])
    )
    assert evidence.state == state and evidence.method == PREMIUM.name


@pytest.mark.parametrize(
    ("top", "accounts", "state"),
    [
        ("0.70", "0.68", "crowded_long"),
        ("0.30", "0.33", "crowded_short"),
        ("0.52", "0.49", "balanced"),
        ("0.70", "0.45", "populations_diverge"),
    ],
)
def test_positioning_states(top: str, accounts: str, state: str) -> None:
    evidence = classify_positioning(
        _window(_ratio("top_positions", [top]), "long_top_positions", 1),
        _window(_ratio("global_accounts", [accounts]), "long_global_accounts", 1),
    )
    assert evidence.state == state and evidence.method == POSITIONING.name
    assert any("not leverage" in item for item in evidence.contradictions)


_FLAT = ["100"] * 13


@pytest.mark.parametrize(
    ("closes", "ois", "state"),
    [
        (_FLAT[:12] + ["101"], _FLAT[:12] + ["101"], "price_up_oi_up"),
        (_FLAT[:12] + ["101"], _FLAT[:12] + ["99"], "price_up_oi_down"),
        (_FLAT[:12] + ["99"], _FLAT[:12] + ["101"], "price_down_oi_up"),
        (_FLAT[:12] + ["99"], _FLAT[:12] + ["99"], "price_down_oi_down"),
        (_FLAT, _FLAT[:12] + ["101"], "oi_change_only"),
        (_FLAT[:12] + ["101"], _FLAT, "price_change_only"),
        (_FLAT, _FLAT, "quiet"),
    ],
)
def test_price_oi_quadrants_carry_alternatives(
    closes: list[str], ois: list[str], state: str
) -> None:
    evidence = classify_price_oi(
        _window(_candles(closes), "close", 13), _window(_oi(ois), "open_interest", 13)
    )
    assert evidence.state == state and evidence.method == DIVERGENCE.name
    assert evidence.nature == "inferred" and len(evidence.contradictions) == 2


def test_price_oi_warms_up_without_lookback() -> None:
    evidence = classify_price_oi(
        _window(_candles(["100"] * 5), "close", 5), _window(_oi(["1"] * 5), "open_interest", 5)
    )
    assert evidence.quality == "warm_up"


def test_relative_extreme_ranks_against_prior_values_only() -> None:
    config = ExtremeConfig(history=20, min_history=10)
    rising = _window(_oi([str(10 + i) for i in range(12)]), "open_interest", 12)
    assert classify_extreme(rising, config).state == "extreme_high"
    falling = _window(_oi([str(30 - i) for i in range(12)]), "open_interest", 12)
    assert classify_extreme(falling, config).state == "extreme_low"
    middle = _window(_oi(["1", "3"] * 5 + ["2"]), "open_interest", 11)
    assert classify_extreme(middle, config).state == "typical"
    change = ExtremeConfig(transform="change", lag=1, history=20, min_history=10)
    jump = _window(_oi([str(10 + i) for i in range(11)] + ["40"]), "open_interest", 12)
    evidence = classify_extreme(jump, change)
    assert evidence.state == "extreme_high" and evidence.method == EXTREME.name
    short = _window(_oi(["1"] * 5), "open_interest", 5)
    assert classify_extreme(short, config).quality == "warm_up"


def test_leverage_proxy_is_estimated_with_declared_limits() -> None:
    config = LeverageConfig(turnover_steps=2, history=10, min_history=5)
    n = 9
    ois = ["100"] * (n - 1) + ["200"]
    evidence = classify_leverage_proxy(
        _window(_oi(ois), "open_interest", n),
        _window(_candles(["10"] * n), "close", n),
        _window(_candles(["10"] * n, volume="1000"), "quote_volume", n),
        config,
    )
    assert evidence.state == "elevated" and evidence.nature == "estimated"
    assert evidence.method == LEVERAGE.name
    assert evidence.measurement("proxy") == Decimal(1)  # 200 * 10 / 2000
    assert any("not account leverage" in item for item in evidence.contradictions)


def test_simultaneous_shift_counts_distinct_metrics() -> None:
    config = ShiftConfig(lag=1, history=20, min_history=8)
    calm = [str(100 + (i % 2)) for i in range(11)]
    oi = _window(_oi(calm + ["120"]), "open_interest", 12)
    price = _window(_candles(calm + ["80"]), "close", 12)
    still = _window(_candles(calm + ["100"]), "close", 12)
    both = classify_shift((oi, price), config)
    assert both.state == "simultaneous_shift" and both.method == SHIFT.name
    assert classify_shift((oi, still), config).state == "isolated_shift"
    with pytest.raises(ValueError, match="distinct"):
        classify_shift((oi, oi), config)


# ---------------------------------------------------------------- stress


_FRAGILE = FragilityConfig(oi_rank=ExtremeConfig(history=20, min_history=10))


def _fragility(closes: list[str], ois: list[str], rates: list[str], top: str | None) -> str:
    n = len(closes)
    ratio = _window(_ratio("top_positions", [top] * n), "long_top_positions", n) if top else None
    return classify_fragility(
        _window(_candles(closes), "close", n),
        _window(_oi(ois), "open_interest", n),
        _window(_funding_latest(rates), "funding_announced", n, mode="latest"),
        ratio,
        _FRAGILE,
    ).state


def test_fragility_requires_high_oi_and_same_side_conditions() -> None:
    closes = [str(100 + i) for i in range(14)]
    ois = [str(1000 + 10 * i) for i in range(14)]
    assert _fragility(closes, ois, ["0.0005"] * 14, "0.7") == "long_side_fragile"
    falling = [str(200 - i) for i in range(14)]
    assert _fragility(falling, ois, ["-0.0002"] * 14, "0.3") == "short_side_fragile"
    # contradictory regimes: longs pay heavily while top traders are short
    assert _fragility(["100"] * 14, ois, ["0.0005"] * 14, "0.3") == "mixed_stretch"
    flat_oi = ["1000", "1010"] * 7
    assert _fragility(closes, flat_oi, ["0.0005"] * 14, "0.7") == "not_fragile"


def test_fragility_evidence_is_inferred_and_versioned() -> None:
    n = 14
    evidence = classify_fragility(
        _window(_candles(["100"] * n), "close", n),
        _window(_oi(["1000"] * n), "open_interest", n),
        _window(_funding_latest(["0.0001"] * n), "funding_announced", n, mode="latest"),
        config=_FRAGILE,
    )
    assert evidence.method == FRAGILITY.name and evidence.method_version == "1"
    assert evidence.nature == "inferred" and evidence.state == "not_fragile"


def _squeeze_inputs(
    closes: list[str], ois: list[str], rates: list[str]
) -> tuple[MetricWindow, MetricWindow, MetricWindow]:
    n = len(closes)
    return (
        _window(_candles(closes), "close", n),
        _window(_oi(ois), "open_interest", n),
        _window(_funding_latest(rates), "funding_announced", n, mode="latest"),
    )


_UP = ["100"] * 4 + ["101", "102", "103"]
_DOWN = ["100"] * 4 + ["99", "98", "97"]
_OI_DROP = ["1000"] * 4 + ["990", "980", "970"]
_SQUEEZE = SqueezeConfig(lookback=3, cascade_buckets=2)


def test_squeeze_patterns_need_move_deleveraging_and_crowding() -> None:
    long = classify_squeeze(*_squeeze_inputs(_DOWN, _OI_DROP, ["0.0003"] * 7), config=_SQUEEZE)
    assert long.state == "long_squeeze_compatible" and long.nature == "hypothesis"
    assert any("cannot be confirmed" in item for item in long.contradictions)
    assert any("do not prove" in item for item in long.contradictions)
    short = classify_squeeze(*_squeeze_inputs(_UP, _OI_DROP, ["-0.0002"] * 7), config=_SQUEEZE)
    assert short.state == "short_squeeze_compatible" and short.method == SQUEEZE.name
    neutral = classify_squeeze(*_squeeze_inputs(_UP, _OI_DROP, ["0.0001"] * 7), config=_SQUEEZE)
    assert neutral.state == "deleveraging_without_crowding"
    rising = classify_squeeze(
        *_squeeze_inputs(_UP, ["1000"] * 4 + ["1010", "1020", "1030"], ["-0.0002"] * 7),
        config=_SQUEEZE,
    )
    assert rising.state == "no_pattern"
    assert any("invalidates" in item for item in rising.contradictions)


def _liquidations(side: str, steps: list[int], n: int) -> LiquidationWindow:
    rows = [_liq(side, "5", _at(i) + timedelta(seconds=10)) for i in steps]
    return liquidation_window(
        rows,
        instrument="BTCUSDT",
        start=_T0,
        step=_STEP,
        as_of=_at(n) + _LAG,
        coverage=((_T0, _at(n) + _LAG, _at(n) + _LAG),),
        required=3,
    )


def test_cascade_requires_observed_same_side_liquidations() -> None:
    down = ["100"] * 4 + ["98", "96", "94"]
    drop = ["1000"] * 4 + ["980", "960", "940"]
    inputs = _squeeze_inputs(down, drop, ["0.0003"] * 7)
    cascade = classify_squeeze(*inputs, _liquidations("SELL", [4, 5, 6], 7), _SQUEEZE)
    assert cascade.state == "long_cascade_compatible"
    assert cascade.measurement("legs_confirmed") == cascade.measurement("legs_total") == 4
    assert len(cascade.inputs) == 4
    opposite = classify_squeeze(*inputs, _liquidations("BUY", [4, 5, 6], 7), _SQUEEZE)
    assert opposite.state == "pattern_invalidated"
    assert any("other side" in item for item in opposite.contradictions)
    silent = classify_squeeze(*inputs, _liquidations("SELL", [], 7), _SQUEEZE)
    assert silent.state == "long_squeeze_compatible"
    uncovered = liquidation_window(
        [],
        instrument="BTCUSDT",
        start=_T0,
        step=_STEP,
        as_of=_at(7) + _LAG,
        coverage=((_T0, _at(2), _at(2)),),
        required=3,
    )
    abstained = classify_squeeze(*inputs, uncovered, _SQUEEZE)
    assert abstained.quality != "valid" and abstained.state == "unknown"


def test_squeeze_config_rejects_looser_cascade() -> None:
    with pytest.raises(ValueError, match="looser"):
        SqueezeConfig(move_pct=Decimal(2), cascade_move_pct=Decimal(1))


def test_expiries_abstain_without_a_qualified_source() -> None:
    evidence = expiry_evidence("options", instrument="BTC", as_of=_T0, horizon=_STEP)
    assert evidence.quality == "unavailable" and evidence.state == "unknown"
    with pytest.raises(ValueError, match="unknown expiry"):
        expiry_evidence("swaps", instrument="BTC", as_of=_T0, horizon=_STEP)  # type: ignore[arg-type]


# ---------------------------------------------------------------- replay and fusion


def test_replay_is_deterministic_and_ignores_later_receipts() -> None:
    closes, ois = _FLAT[:12] + ["101"], _FLAT[:12] + ["99"]
    first = classify_price_oi(
        _window(_candles(closes), "close", 13), _window(_oi(ois), "open_interest", 13)
    )
    late = _oi(ois) + [
        _obs(OpenInterest(period="5m", base_quantity=Decimal(1)), _at(13), lag=_LAG * 10)
    ]
    again = classify_price_oi(
        _window(_candles(closes), "close", 13), _window(late, "open_interest", 13)
    )
    assert first.fingerprint() == again.fingerprint()
    assert first.available_at is not None and first.available_at <= first.as_of


def test_overlap_marks_shared_populations() -> None:
    step = timedelta(minutes=1)
    rows = [_liq("SELL", "2", _T0 + timedelta(seconds=30))]
    window = liquidation_window(
        rows,
        instrument="BTCUSDT",
        start=_T0,
        step=step,
        as_of=_T0 + step * 3,
        coverage=((_T0, _T0 + step * 3, _T0 + step * 3),),
        required=3,
    )
    observed = observed_liquidations(rows, start=_T0, end=_T0 + step * 3, as_of=_T0 + step * 3)
    f32 = classify_liquidations(observed)
    assert window.evidence_input().series.source == f32.inputs[0].series.source
    mark, index = _stream(MarkPrice, ["100", "100"]), _stream(IndexPrice, ["100", "100"])
    funding = metric_window(
        [
            _obs(
                FundingRate(state="announced", effective_at=_at(9), rate=Decimal("0.0001")),
                _at(i + 1, timedelta(seconds=1)),
            )
            for i in range(2)
        ],
        metric="funding_announced",
        start=_T0,
        step=timedelta(seconds=1),
        as_of=_at(2, timedelta(seconds=1)) + _LAG,
        required=2,
        mode="latest",
        max_age=timedelta(seconds=1),
    )
    pairs = overlapping_evidence(
        (classify_premium(mark, index), classify_funding(funding, FundingConfig(required=2)))
    )
    assert pairs == ((0, 1),)


def test_threshold_perturbation_keeps_clear_cases_stable() -> None:
    closes, ois = _FLAT[:12] + ["102"], _FLAT[:12] + ["98"]
    states = {
        classify_price_oi(
            _window(_candles(closes), "close", 13),
            _window(_oi(ois), "open_interest", 13),
            DivergenceConfig(price_pct=Decimal(p), oi_pct=Decimal(o)),
        ).state
        for p in ("0.2", "0.3", "0.5", "1")
        for o in ("0.3", "0.5", "1")
    }
    assert states == {"price_up_oi_down"}


# ---------------------------------------------------------------- review fixes


def test_liquidation_bucket_is_not_available_before_its_coverage_proof() -> None:
    step = timedelta(minutes=1)
    marks = [
        _obs(MarkPrice(price=Decimal(1)), _T0 + timedelta(seconds=s), lag=timedelta(seconds=3))
        for s in range(0, 186)
    ]
    marks = [row.model_copy(update={"resource": "x@markPrice@1s"}) for row in marks]
    as_of = _T0 + timedelta(seconds=188)
    spans = stream_coverage(
        marks,
        resource="x@markPrice@1s",
        as_of=as_of,
        max_gap=timedelta(seconds=2),
        lag=timedelta(seconds=2),
    )
    window = liquidation_window(
        [], instrument="BTCUSDT", start=_T0, step=step, as_of=as_of, coverage=spans, required=3
    )
    assert window.buckets[-1].end_at == _T0 + step * 3
    proof = max(row.committed_at for row in marks if row.committed_at and row.committed_at <= as_of)
    assert window.evidence_input().available_at == proof > window.buckets[-1].end_at
    future = ((_T0, _T0 + step * 3, as_of + _LAG),)
    unproven = liquidation_window(
        [], instrument="BTCUSDT", start=_T0, step=step, as_of=as_of, coverage=future, required=1
    )
    assert unproven.quality == "unavailable"


def test_premium_pairs_by_grid_time_when_lengths_differ() -> None:
    mark = _stream(MarkPrice, ["100"] * 9 + ["100.1"])
    index = _stream(IndexPrice, ["100"] * 10)
    short_index = metric_window(
        [
            _obs(IndexPrice(price=Decimal(100)), _at(i + 1, timedelta(seconds=1)))
            for i in range(2, 10)
        ],
        metric="index_price",
        start=_T0,
        step=timedelta(seconds=1),
        as_of=_at(10, timedelta(seconds=1)) + _LAG,
        required=8,
        mode="latest",
        max_age=timedelta(seconds=1),
    )
    assert classify_premium(mark, index).state == "premium"
    evidence = classify_premium(mark, short_index)
    assert evidence.state == "premium" and evidence.measurement("points") == 9


def test_distinct_values_within_tolerance_are_conflicts() -> None:
    step = timedelta(hours=8)
    rows = [
        _obs(FundingRate(state="applied", effective_at=t, rate=Decimal(r)), t)
        for t, r in ((_T0 + step, "0.0001"), (_T0 + step + timedelta(milliseconds=3), "0.005"))
    ]
    window = metric_window(
        rows,
        metric="funding_applied",
        start=_T0,
        step=step,
        as_of=_T0 + step + _LAG * 2,
        required=1,
        tolerance=timedelta(milliseconds=5),
    )
    assert window.quality == "insufficient" and window.conflicts == 1


def test_funding_config_rejects_degenerate_scales_and_scores_negative_side() -> None:
    with pytest.raises(ValueError, match="positive high"):
        FundingConfig(
            extreme_high=Decimal(0),
            elevated_high=Decimal("-0.0001"),
            shorts_pay_below=Decimal("-0.0002"),
            extreme_low=Decimal("-0.001"),
        )
    window = _window(_funding_latest(["-0.0005"] * 3), "funding_announced", 3, mode="latest")
    evidence = classify_funding(window)
    assert evidence.state == "shorts_pay_extreme" and evidence.strength == 100
    assert evidence.nature == "estimated" and "announced" in evidence.explanation


def test_short_cascade_and_misaligned_liquidations() -> None:
    up = ["100"] * 4 + ["102", "104", "106"]
    drop = ["1000"] * 4 + ["980", "960", "940"]
    inputs = _squeeze_inputs(up, drop, ["-0.0002"] * 7)
    cascade = classify_squeeze(*inputs, _liquidations("BUY", [4, 5, 6], 7), _SQUEEZE)
    assert cascade.state == "short_cascade_compatible"
    assert any("sampled snapshot" in item for item in cascade.contradictions)
    behind = liquidation_window(
        [],
        instrument="BTCUSDT",
        start=_T0,
        step=_STEP,
        as_of=_at(7) + _LAG,
        coverage=((_T0, _at(6), _at(6)),),
        required=3,
    )
    late = classify_squeeze(*inputs, behind, _SQUEEZE)
    assert late.state == "short_squeeze_compatible"
    assert any("not covered" in item for item in late.contradictions)


def test_leverage_proxy_depressed_and_bounds() -> None:
    config = LeverageConfig(turnover_steps=2, history=10, min_history=5)
    n = 9
    evidence = classify_leverage_proxy(
        _window(_oi(["100"] * (n - 1) + ["50"]), "open_interest", n),
        _window(_candles(["10"] * n), "close", n),
        _window(_candles(["10"] * n), "quote_volume", n),
        config,
    )
    assert evidence.state == "depressed"
    assert evidence.strength is not None and 0 <= evidence.strength <= 100
    assert evidence.margin is not None and evidence.margin >= 0


def test_fragility_rejects_unreachable_condition_count() -> None:
    n = 14
    with pytest.raises(ValueError, match="two conditions"):
        classify_fragility(
            _window(_candles(["100"] * n), "close", n),
            _window(_oi(["1000"] * n), "open_interest", n),
            _window(_funding_latest(["0.0001"] * n), "funding_announced", n, mode="latest"),
            config=FragilityConfig(min_conditions=3),
        )


def test_windows_are_trimmed_to_their_latest_common_grid_time() -> None:
    closes = _FLAT[:12] + ["101", "150"]
    ois = _FLAT[:12] + ["99"]
    close = _window(_candles(closes), "close", 14, required=13)
    oi = metric_window(
        _oi(ois),
        metric="open_interest",
        start=_T0,
        step=_STEP,
        as_of=_at(14) + _LAG,
        required=13,
        resolution="5m",
    )
    assert close.points[-1].at == _at(14) and oi.points[-1].at == _at(13)
    evidence = classify_price_oi(close, oi)
    assert evidence.state == "price_up_oi_down"
    assert {item.window_end for item in evidence.inputs} == {_at(13)}
