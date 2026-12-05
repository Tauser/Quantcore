"""Synthetic controlled flows and books for the F3.2 smart-money/liquidity evidence."""

from datetime import UTC, datetime, timedelta
from decimal import Decimal as D

import pytest
from test_derivatives_liquidations import liquidation

from quantcore.domain.microstructure import (
    AggregateTrade,
    MicroInstrument,
    MicroObservation,
    PriceLevel,
    Provenance,
    Trade,
)
from quantcore.intelligence.evidence import overlapping_evidence
from quantcore.intelligence.flow_book import (
    DepthConfig,
    ResilienceConfig,
    classify_depth,
    classify_resilience,
)
from quantcore.intelligence.flow_external import (
    EXTERNAL_FLOWS,
    classify_liquidations,
    external_flow_evidence,
)
from quantcore.intelligence.flow_trades import (
    AbsorptionConfig,
    AccumulationConfig,
    PressureConfig,
    SweepConfig,
    classify_absorption,
    classify_accumulation,
    classify_flow_pressure,
    classify_spot_futures,
    classify_sweep,
)
from quantcore.intelligence.flow_window import (
    RESEARCH_ONLY_NOTE,
    book_window,
    coverage_watermark,
    flow_window,
)
from quantcore.quantitative.derivatives_liquidations import observed_liquidations
from quantcore.quantitative.orderflow_book import DepthView
from quantcore.quantitative.orderflow_trades import select_trades

pytestmark = pytest.mark.synthetic

START = datetime(2026, 1, 1, tzinfo=UTC)
STEP = timedelta(seconds=1)
SPOT = MicroInstrument(market="spot", symbol="BTCUSDT", base_asset="BTC", quote_asset="USDT")
FUTURES = MicroInstrument(
    market="usd-m-futures", symbol="BTCUSDT", base_asset="BTC", quote_asset="USDT"
)
SMALL = {"min_records": 4, "min_active_buckets": 3}

type Fill = tuple[str, str, str]  # price, quantity, aggressor side


def _at(seconds: float) -> datetime:
    return START + timedelta(seconds=seconds)


def observation(
    identifier: int,
    event: datetime,
    price: str,
    quantity: str,
    side: str,
    *,
    delay: timedelta = timedelta(milliseconds=50),
    instrument: MicroInstrument = SPOT,
    aggregate: bool = False,
    rpi: bool | None = None,
) -> MicroObservation:
    data: Trade | AggregateTrade
    if aggregate:
        data = AggregateTrade(
            aggregate_trade_id=identifier,
            first_trade_id=identifier,
            last_trade_id=identifier,
            price=D(price),
            quantity=D(quantity),
            buyer_is_maker=side == "sell",
        )
    else:
        data = Trade(
            trade_id=identifier,
            price=D(price),
            quantity=D(quantity),
            buyer_is_maker=side == "sell",
            is_rpi=rpi,
        )
    return MicroObservation(
        instrument=instrument,
        data=data,
        provenance=Provenance(
            transport="websocket",
            resource="synthetic",
            coverage="aggregate" if aggregate else "order_book_trades",
            event_at=event,
            received_at=event,
            processed_at=event,
            precommit_at=event,
            committed_at=event + delay,
            quality="qualified",
        ),
    )


def tape(
    buckets: list[list[Fill]], *, first_id: int = 1, **options: object
) -> list[MicroObservation]:
    """Trades spread inside each one-second bucket, with consecutive IDs."""

    rows = []
    identifier = first_id
    for index, fills in enumerate(buckets):
        for offset, (price, quantity, side) in enumerate(fills):
            event = _at(index + (offset + 1) / (len(fills) + 2))
            rows.append(observation(identifier, event, price, quantity, side, **options))  # type: ignore[arg-type]
            identifier += 1
    return rows


def window(
    rows: list[MicroObservation],
    seconds: int,
    *,
    as_of: datetime | None = None,
    instrument: MicroInstrument = SPOT,
    feed: str = "trade",
    **options: object,
):
    selection = select_trades(
        rows,
        instrument=instrument,
        feed=feed,  # type: ignore[arg-type]
        start=START,
        end=_at(seconds),
        as_of=as_of or _at(seconds + 0.5),
    )
    return flow_window(selection, step=STEP, **options)  # type: ignore[arg-type]


def buying(price: str = "100") -> list[Fill]:
    return [(price, "2", "buy"), (price, "1", "sell")]


def selling(price: str = "100") -> list[Fill]:
    return [(price, "1", "buy"), (price, "2", "sell")]


# Flow windows -----------------------------------------------------------------


def test_window_buckets_exact_totals_keep_empty_and_drop_open_bucket() -> None:
    rows = tape([buying("100"), [], [("101", "3", "sell")], buying("102")])
    result = window(rows, 4, as_of=_at(3.5))
    assert result.quality == "valid"
    assert len(result.buckets) == 3
    first, empty, third = result.buckets
    assert (first.buy_base, first.sell_base, first.buy_quote) == (2, 1, 200)
    assert (empty.count, empty.first_price, empty.total_base) == (0, None, 0)
    assert (third.delta_base, third.high, third.low) == (-3, 101, 101)
    assert result.evidence_input().count == 3
    assert result.series.source == "binance-executions"


def test_receipt_after_cutoff_is_missing_knowledge() -> None:
    late = timedelta(seconds=2)
    rows = tape([buying()] * 3)
    rows.append(observation(7, _at(2.9), "100", "50", "sell", delay=late))
    before = window(rows, 3, as_of=_at(3.5))
    after = window(rows, 3, as_of=_at(4.95))
    assert before.buckets[-1].sell_base == 1 and before.observed_records == 6
    assert after.buckets[-1].sell_base == 51
    assert after.buckets[-1].available_at == _at(4.9)
    assert before.missing_ids == 0


def test_coverage_problems_abstain() -> None:
    rows = tape([buying()] * 4)
    gap = [row for row in rows if row.data.trade_id != 3]  # type: ignore[union-attr]
    assert window(gap, 4).quality == "gap"
    assert window(gap, 4, max_missing_share=D("0.2")).quality == "valid"
    conflict = rows + [observation(2, rows[1].provenance.event_at, "999", "1", "buy")]  # type: ignore[arg-type]
    assert window(conflict, 4).quality == "insufficient"
    assert window(rows, 4, as_of=_at(9)).quality == "stale"
    empty = window([], 4, as_of=_at(0.5))
    assert empty.quality == "unavailable"
    evidence = classify_flow_pressure(empty)
    assert (evidence.state, evidence.quality, evidence.strength) == ("unknown", "unavailable", None)


# Pressure, persistence and fragility --------------------------------------------


def test_persistent_buy_and_sell_pressure() -> None:
    config = PressureConfig(**SMALL)
    buy = classify_flow_pressure(window(tape([buying()] * 5), 5), config)
    sell = classify_flow_pressure(window(tape([selling()] * 5), 5), config)
    assert (buy.state, sell.state) == ("buy_persistent", "sell_persistent")
    assert abs(buy.measurement("delta_share") * 3 - 1) < D("1e-40")
    assert buy.measurement("agreeing_share") == 1
    assert buy.quality == "valid" and buy.nature == "inferred"
    assert buy.measurement("rpi_coverage_code") == 0
    assert "RPI classification unknown for observed trades" in buy.contradictions


def test_single_burst_is_fragile_and_balanced_flow_is_balanced() -> None:
    config = PressureConfig(**SMALL)
    burst = [[("100", "1", "buy"), ("100", "1", "sell")]] * 4 + [[("100", "10", "buy")]]
    fragile = classify_flow_pressure(window(tape(burst), 5), config)
    assert fragile.state == "buy_fragile"
    assert fragile.measurement("max_bucket_contribution") == 1
    balanced = classify_flow_pressure(window(tape(burst[:4]), 4), config)
    assert balanced.state == "balanced"
    # Every bucket agrees, but one bucket carries most of the delta.
    concentrated = [buying()] * 4 + [[("100", "20", "buy")]]
    result = classify_flow_pressure(window(tape(concentrated), 5), config)
    assert result.state == "buy_fragile" and result.measurement("agreeing_share") == 1
    # The delta is spread out, but only half of the buckets agree.
    split = [[("100", "3", "buy")], [("100", "1", "sell")]] * 3
    result = classify_flow_pressure(window(tape(split), 6), config)
    assert result.state == "buy_fragile"
    assert result.measurement("max_bucket_contribution") == D("0.5")


def test_thin_sample_and_unreported_rpi_abstain() -> None:
    rows = window(tape([buying()] * 5), 5)
    assert classify_flow_pressure(rows).quality == "insufficient"
    strict = PressureConfig(**SMALL, require_rpi_reported=True)
    assert classify_flow_pressure(rows, strict).quality == "insufficient"


# Absorption, regimes and alternatives -------------------------------------------


def _wiggle(center: int, width: str, side: str) -> list[Fill]:
    low, high = D(center) - D(width), D(center) + D(width)
    return [(str(low), "1", side), (str(high), "3", side), (str(D(center)), "1", "sell")]


def test_absorption_candidate_is_a_hypothesis_with_alternatives() -> None:
    flat = window(tape([_wiggle(100, "0.5", "buy")] * 5), 5)
    evidence = classify_absorption(flat, AbsorptionConfig(**SMALL))
    assert evidence.state == "buy_absorption_candidate"
    assert evidence.nature == "hypothesis"
    assert "alternatives" in evidence.explanation and "whale" not in evidence.explanation
    rising = window(tape([_wiggle(100 + i, "0.5", "buy") for i in range(5)]), 5)
    assert classify_absorption(rising, AbsorptionConfig(**SMALL)).state == "none"


def test_absorption_progress_is_scaled_by_the_volatility_regime() -> None:
    config = AbsorptionConfig(**SMALL)
    # The same 2-unit net rise is small against wide buckets and large against narrow ones.
    volatile = [_wiggle(100, "3", "buy") for _ in range(4)] + [_wiggle(102, "3", "buy")]
    calm = [_wiggle(100, "0.5", "buy") for _ in range(4)] + [_wiggle(102, "0.5", "buy")]
    assert classify_absorption(window(tape(volatile), 5), config).state == (
        "buy_absorption_candidate"
    )
    assert classify_absorption(window(tape(calm), 5), config).state == "none"


def test_sell_absorption_and_zero_scale_abstains() -> None:
    config = AbsorptionConfig(**SMALL)
    mirrored = [[("99.5", "1", "sell"), ("100.5", "3", "sell"), ("100", "1", "buy")]] * 5
    assert classify_absorption(window(tape(mirrored), 5), config).state == (
        "sell_absorption_candidate"
    )
    flat = classify_absorption(window(tape([buying()] * 5), 5), config)
    assert flat.quality == "domain" and flat.state == "unknown"


# Sweeps -------------------------------------------------------------------------


def _range(n: int) -> list[list[Fill]]:
    return [[("99", "1", "buy"), ("101", "1", "sell"), ("100", "1", "buy")] for _ in range(n)]


def test_sweep_up_candidate_versus_breakout_held() -> None:
    config = SweepConfig(**SMALL, lookback_buckets=4, confirm_buckets=2)
    probe = [("101", "1", "buy"), ("103", "5", "buy")]
    swept = classify_sweep(window(tape(_range(4) + [probe] + _range(2)), 7), config)
    assert swept.state == "sweep_up_candidate" and swept.nature == "hypothesis"
    assert "no claim about stop orders" in swept.explanation
    held = _range(4) + [probe, [("104", "1", "buy")], [("104", "1", "sell")]]
    assert classify_sweep(window(tape(held), 7), config).state == "breakout_up_held"


def test_sweep_down_two_sided_and_passive_probe() -> None:
    config = SweepConfig(**SMALL, lookback_buckets=4, confirm_buckets=2)
    down = [("99", "1", "sell"), ("97", "5", "sell")]
    assert classify_sweep(window(tape(_range(4) + [down] + _range(2)), 7), config).state == (
        "sweep_down_candidate"
    )
    both = [("97", "5", "sell"), ("103", "1", "buy")]
    assert classify_sweep(window(tape(_range(4) + [both] + _range(2)), 7), config).state == (
        "two_sided_probe"
    )
    passive = [("103", "1", "buy"), ("101", "5", "sell")]
    result = classify_sweep(window(tape(_range(4) + [passive] + _range(2)), 7), config)
    assert result.state == "none" and "probe without aggressive flow" in result.contradictions
    short = classify_sweep(window(tape(_range(4)), 4), config)
    assert short.quality == "insufficient"


# Accumulation / distribution ------------------------------------------------------


def test_accumulation_distribution_and_directional_price() -> None:
    zigzag = ["100", "101", "100", "101", "100", "101"]
    accumulate = [[(p, "3", "buy"), (p, "1", "sell")] for p in zigzag]
    distribute = [[(p, "1", "buy"), (p, "3", "sell")] for p in zigzag]
    trend = [[(str(100 + i), "3", "buy"), (str(100 + i), "1", "sell")] for i in range(6)]
    results = [
        classify_accumulation(window(tape(path), 6), AccumulationConfig(**SMALL)).state
        for path in (accumulate, distribute, trend)
    ]
    assert results == ["accumulation_hypothesis", "distribution_hypothesis", "not_range_bound"]
    neutral = [[(p, "1", "buy"), (p, "1", "sell")] for p in zigzag]
    assert classify_accumulation(window(tape(neutral), 6), AccumulationConfig(**SMALL)).state == (
        "none"
    )


# Spot / futures -------------------------------------------------------------------


def test_spot_futures_alignment_divergence_and_research_only() -> None:
    config = {"min_records": 4, "min_active_buckets": 3}
    from quantcore.intelligence.flow_trades import SpotFuturesConfig

    spot = window(tape([buying()] * 4), 4)
    long_futures = window(tape([buying()] * 4, instrument=FUTURES), 4, instrument=FUTURES)
    short_futures = window(tape([selling()] * 4, instrument=FUTURES), 4, instrument=FUTURES)
    aligned = classify_spot_futures(spot, long_futures, SpotFuturesConfig(**config))
    assert aligned.state == "aligned_buy" and aligned.market == "spot+usd-m-futures"
    assert RESEARCH_ONLY_NOTE in aligned.explanation
    split = classify_spot_futures(spot, short_futures, SpotFuturesConfig(**config))
    assert split.state == "spot_buy_futures_sell" and split.contradictions
    with pytest.raises(ValueError, match="bucket boundaries"):
        classify_spot_futures(
            spot,
            window(tape([buying()] * 3, instrument=FUTURES), 3, instrument=FUTURES),
        )
    with pytest.raises(ValueError, match="one Spot"):
        classify_spot_futures(long_futures, spot)


# Book: depth, sampling delay, resilience -------------------------------------------


def book(
    update: int,
    observed: float,
    *,
    bid: str = "5",
    ask: str = "5",
    spread: str = "1",
    delay: float = 0.05,
) -> DepthView:
    mid = D(100)
    half = D(spread) / 2
    return DepthView(
        instrument=SPOT,
        generation="g1",
        update_id=update,
        predecessor=update - 1,
        state="synchronized",
        observed_at=_at(observed),
        available_at=_at(observed + delay),
        bid_floor=D(80),
        ask_ceiling=D(120),
        bids=(
            PriceLevel(price=mid - half, quantity=D(bid)),
            PriceLevel(price=mid - half - 1, quantity=D(bid)),
        ),
        asks=(
            PriceLevel(price=mid + half, quantity=D(ask)),
            PriceLevel(price=mid + half + 1, quantity=D(ask)),
        ),
    )


def sampled(views: list[DepthView], seconds: int, **options: object):
    return book_window(
        views,
        start=START,
        step=STEP,
        as_of=_at(seconds),
        max_age=timedelta(seconds=2),
        required=3,
        **options,  # type: ignore[arg-type]
    )


def test_book_sampling_uses_only_views_visible_at_each_sample() -> None:
    late = book(2, 0.5, bid="9", delay=1.0)  # observed 0.5s, visible only at 1.5s
    result = sampled([book(1, 0.2), late], 2)
    first, second = result.samples
    assert first.metrics.top_bid.base == 10 and second.metrics.top_bid.base == 18
    assert result.references() == ("book:g1:1", "book:g1:2")
    assert result.evidence_input().window_end == _at(2)


def test_book_gap_and_staleness_abstain() -> None:
    views = [book(i, i - 0.5) for i in range(1, 4)] + [book(9, 8.5)]
    gap = sampled(views, 9)
    assert gap.quality == "gap" and gap.missing_samples == 4
    stale = sampled([book(1, 0.5)], 6)
    assert stale.quality == "stale" and len(stale.samples) == 2 and stale.missing_samples == 4
    assert sampled([book(1, 7.5)], 6).quality == "unavailable"
    assert classify_depth(sampled(views, 9)).quality == "gap"


def test_depth_imbalance_states_and_caveats() -> None:
    config = DepthConfig(min_samples=4)
    heavy = sampled([book(i, i - 0.5, bid="9", ask="3") for i in range(1, 7)], 6)
    evidence = classify_depth(heavy, config)
    assert evidence.state == "bid_heavy" and evidence.measurement("median_top_imbalance") == D(
        "0.5"
    )
    assert "visible quotes can be cancelled before any execution" in evidence.contradictions
    even = classify_depth(sampled([book(i, i - 0.5) for i in range(1, 7)], 6), config)
    assert even.state == "balanced"
    light = [book(i, i - 0.5, bid="3", ask="9") for i in range(1, 7)]
    assert classify_depth(sampled(light, 6), config).state == "ask_heavy"
    assert classify_depth(sampled(light, 6)).quality == "insufficient"


def _resilience(depths: list[str]):
    views = [book(i + 1, i + 0.5, bid=d, ask=d) for i, d in enumerate(depths)]
    return classify_resilience(
        sampled(views, len(depths)),
        ResilienceConfig(baseline_samples=4, recovery_samples=3),
    )


def test_resilience_states_after_a_depth_shock() -> None:
    assert _resilience(["5"] * 8).state == "no_shock"
    recovered = _resilience(["5"] * 4 + ["1", "2", "5", "5"])
    assert recovered.state == "resilient" and recovered.measurement("recovery_samples") == 2
    assert "net visible change" in recovered.explanation
    assert _resilience(["5"] * 4 + ["1", "1", "1", "1"]).state == "not_recovered"
    assert _resilience(["5"] * 5 + ["1", "1"]).state == "recovering"
    assert _resilience(["5"] * 4).quality == "insufficient"


def test_spread_jump_is_a_shock() -> None:
    views = [book(i + 1, i + 0.5) for i in range(5)] + [book(6, 5.5, spread="4")]
    result = classify_resilience(
        sampled(views, 6), ResilienceConfig(baseline_samples=4, recovery_samples=3)
    )
    assert result.state == "recovering"


# External flows and liquidations ----------------------------------------------------


def test_external_flows_are_explicitly_absent() -> None:
    for kind in EXTERNAL_FLOWS:
        evidence = external_flow_evidence(
            kind, instrument="BTC", as_of=START, horizon=timedelta(days=1)
        )
        assert (evidence.quality, evidence.state, evidence.inputs) == ("unavailable", "unknown", ())
        assert "reserved for F8" in evidence.explanation


def test_observed_liquidations_are_sampled_and_go_stale() -> None:
    event = liquidation()
    start = event.event_at - timedelta(seconds=1)  # type: ignore[operator]
    end = start + timedelta(seconds=3)
    observed = observed_liquidations([event], start=start, end=end, as_of=end)
    evidence = classify_liquidations(observed)
    assert evidence.state == "long_dominant" and evidence.nature == "observed"
    assert any("not inferred" in item for item in evidence.contradictions)
    assert RESEARCH_ONLY_NOTE in evidence.explanation
    later = observed_liquidations([event], start=start, end=end, as_of=end + timedelta(seconds=7))
    assert classify_liquidations(later).quality == "stale"
    quiet_end = start - timedelta(seconds=10)
    nothing = observed_liquidations(
        [event], start=quiet_end - timedelta(seconds=3), end=quiet_end, as_of=quiet_end
    )
    assert classify_liquidations(nothing).state == "none_observed"


# Double counting and replay ---------------------------------------------------------


def test_overlapping_inputs_flag_double_counting() -> None:
    rows = tape([_wiggle(100, "0.5", "buy")] * 5)
    trades = window(rows, 5)
    aggregates = window(
        tape([_wiggle(100, "0.5", "buy")] * 5, aggregate=True), 5, feed="aggregate_trade"
    )
    depth = sampled([book(i, i - 0.5) for i in range(1, 6)], 5)
    evidence = (
        classify_flow_pressure(trades, PressureConfig(**SMALL)),
        classify_absorption(trades, AbsorptionConfig(**SMALL)),
        classify_flow_pressure(aggregates, PressureConfig(**SMALL)),
        classify_depth(depth, DepthConfig(min_samples=4)),
    )
    assert overlapping_evidence(evidence) == ((0, 1), (0, 2), (1, 2))
    assert overlapping_evidence((evidence[0], classify_depth(depth))) == ()
    with pytest.raises(ValueError, match="mix"):
        select_trades(
            rows + tape([buying()], aggregate=True),
            instrument=SPOT,
            feed="trade",
            start=START,
            end=_at(5),
            as_of=_at(6),
        )


def test_replay_is_deterministic_and_cutoff_bound() -> None:
    rows = tape([_wiggle(100, "0.5", "buy")] * 5)
    first = classify_absorption(window(rows, 5), AbsorptionConfig(**SMALL))
    again = classify_absorption(window(list(reversed(rows)), 5), AbsorptionConfig(**SMALL))
    assert first.fingerprint() == again.fingerprint()
    assert first.valid_until == _at(7)
    assert all(item.available_at <= first.as_of for item in first.inputs)


# Review fixes: staleness, coverage reach, scoped gaps, units and edge states -----------


def test_staleness_beyond_validity_is_rejected_and_expired_input_abstains() -> None:
    rows = tape([buying()] * 5)
    selection = select_trades(
        rows, instrument=SPOT, feed="trade", start=START, end=_at(5), as_of=_at(6.5)
    )
    with pytest.raises(ValueError, match="staleness"):
        flow_window(selection, step=STEP, stale_after=3)
    with pytest.raises(ValueError, match="staleness"):
        sampled([book(1, 0.5)], 3, stale_after=3)
    late = flow_window(selection, step=STEP)
    assert late.quality == "valid"
    assert classify_flow_pressure(late, PressureConfig(**SMALL)).state == "buy_persistent"


def test_trailing_empty_buckets_need_a_coverage_watermark() -> None:
    rows = tape([buying()] * 3 + [[], [], []])
    stopped = window(rows, 6)
    assert stopped.quality == "insufficient" and "reach" in stopped.note
    assert classify_flow_pressure(stopped, PressureConfig(**SMALL)).state == "unknown"
    later = rows + [observation(7, _at(6.2), "100", "1", "buy")]
    mark = coverage_watermark(later, instrument=SPOT, as_of=_at(6.5))
    assert mark == _at(6.2)
    quiet = select_trades(
        later, instrument=SPOT, feed="trade", start=START, end=_at(6), as_of=_at(6.5)
    )
    assert flow_window(quiet, step=STEP, watermark=mark).quality == "valid"
    early = coverage_watermark(later, instrument=SPOT, as_of=_at(6.21))
    assert flow_window(quiet, step=STEP, watermark=early).quality == "insufficient"


def test_gap_only_in_the_open_bucket_does_not_spoil_closed_buckets() -> None:
    rows = tape([buying()] * 5)
    rows = [row for row in rows if row.data.trade_id != 9]  # type: ignore[union-attr]
    closed = window(rows, 5, as_of=_at(4.5))
    assert closed.quality == "valid" and closed.missing_ids == 0 and len(closed.buckets) == 4
    assert window(rows, 5).quality == "gap"


def test_rpi_reported_coverage_and_quote_units() -> None:
    rows = tape([buying()] * 4, instrument=FUTURES, rpi=False)
    futures = window(rows, 4, instrument=FUTURES)
    assert futures.rpi_coverage == "reported" and futures.quote_unit == "USDT"
    evidence = classify_flow_pressure(futures, PressureConfig(**SMALL))
    assert evidence.measurement("rpi_coverage_code") == 2
    assert evidence.measurement("known_rpi_share") == 0
    assert not any("RPI" in item for item in evidence.contradictions)
    strict = PressureConfig(**SMALL, require_rpi_reported=True)
    assert classify_flow_pressure(futures, strict).quality == "valid"
    from quantcore.intelligence.flow_trades import SpotFuturesConfig

    both = classify_spot_futures(
        window(tape([buying()] * 4), 4), futures, SpotFuturesConfig(**SMALL)
    )
    assert both.measurement("spot_rpi_coverage_code") == 0
    assert next(m for m in both.measurements if m.name == "spot_quote_notional").unit == "USDT"


def test_spot_futures_abstains_when_one_side_abstains() -> None:
    spot = window(tape([buying()] * 3 + [[], [], []]), 6)
    futures = window(tape([buying()] * 6, instrument=FUTURES), 6, instrument=FUTURES)
    result = classify_spot_futures(spot, futures)
    assert (result.quality, result.state) == ("insufficient", "unknown")


def test_sweep_close_at_level_counts_as_returned_and_adverse_absorption_is_none() -> None:
    config = SweepConfig(**SMALL, lookback_buckets=4, confirm_buckets=2)
    probe = [("101", "1", "buy"), ("103", "5", "buy")]
    at_level = _range(4) + [probe, [("101", "1", "buy")], [("101", "1", "sell")]]
    assert classify_sweep(window(tape(at_level), 7), config).state == "sweep_up_candidate"
    falling = [_wiggle(100 - 2 * i, "0.5", "buy") for i in range(5)]
    assert classify_absorption(window(tape(falling), 5), AbsorptionConfig(**SMALL)).state == (
        "none"
    )


def test_liquidation_short_side_and_zero_execution() -> None:
    event = liquidation()
    start = event.event_at - timedelta(seconds=1)  # type: ignore[operator]
    end = start + timedelta(seconds=3)
    data = event.model_dump()
    data["data"]["order_side"] = "BUY"
    short = observed_liquidations(
        [type(event).model_validate(data)], start=start, end=end, as_of=end
    )
    assert classify_liquidations(short).state == "short_dominant"
    data["data"].update(filled_base=D(0), last_filled_base=D(0))
    unfilled = observed_liquidations(
        [type(event).model_validate(data)], start=start, end=end, as_of=end
    )
    assert classify_liquidations(unfilled).quality == "insufficient"


def test_disjoint_windows_of_one_population_do_not_overlap() -> None:
    rows = tape([buying()] * 10)
    first = select_trades(
        rows, instrument=SPOT, feed="trade", start=START, end=_at(5), as_of=_at(5.5)
    )
    second = select_trades(
        rows, instrument=SPOT, feed="trade", start=_at(5), end=_at(10), as_of=_at(10.5)
    )
    config = PressureConfig(**SMALL)
    left = classify_flow_pressure(flow_window(first, step=STEP), config)
    right = classify_flow_pressure(flow_window(second, step=STEP), config)
    assert left.quality == right.quality == "valid"
    assert overlapping_evidence((left, right)) == ()
