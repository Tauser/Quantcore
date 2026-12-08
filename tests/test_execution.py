"""Synthetic controlled cases for the F5.2 execution simulator, ledger and links."""

from datetime import UTC, datetime, timedelta
from decimal import Decimal as D

import pytest
from hypothesis import given, settings
from hypothesis import strategies as st
from pydantic import ValidationError
from test_backtest_replay import BTC, T0, dataset, full, replay
from test_risk_engine import KEY as MARGIN_KEY
from test_risk_engine import book, intent, run
from test_risk_engine import spec as risk_spec

from quantcore.execution.ledger import FundingEvent, Ledger, LedgerError
from quantcore.execution.links import BarFeed, bracket_from_decision, run_sensitivity
from quantcore.execution.model import ExecutionModel
from quantcore.execution.orders import Fill, Order
from quantcore.execution.simulator import ExecutionSimulator, SimulationError
from quantcore.quantitative.indicator_types import IndicatorBar
from quantcore.risk.contracts import InstrumentSpec, Portfolio, RiskPolicy
from quantcore.risk.decision import RiskDecision
from quantcore.strategy.contracts import StrategyDecision

pytestmark = pytest.mark.synthetic

T = datetime(2026, 1, 1, 12, tzinfo=UTC)
FIVE = timedelta(minutes=5)
ASSET = "synthetic|spot|BTCUSDT"
MARGIN = MARGIN_KEY


def asset_spec(**update: object) -> InstrumentSpec:
    return risk_spec(ASSET, "asset", **update)


def margin_spec(**update: object) -> InstrumentSpec:
    return risk_spec(MARGIN, "margin", **update)


def bar(
    index: int,
    open_: str = "100",
    high: str = "101",
    low: str = "99",
    close: str | None = None,
    volume: str = "1000",
) -> IndicatorBar:
    opened = T + FIVE * index
    return IndicatorBar(
        open_at=opened,
        end_at=opened + FIVE,
        available_at=opened + FIVE + timedelta(seconds=2),
        open=D(open_),
        high=D(high),
        low=D(low),
        close=D(open_ if close is None else close),
        base_volume=D(volume),
        reference=f"synthetic-{index}",
    )


def after(index: int) -> datetime:
    """First instant a consumer can act on ``bar(index)``: its availability."""

    return T + FIVE * (index + 1) + timedelta(seconds=2)


def make(
    key: str = ASSET,
    cash: str = "10000",
    *,
    approval: bool = False,
    **model: object,
) -> tuple[ExecutionSimulator, Ledger]:
    specs = (asset_spec(),) if key == ASSET else (margin_spec(),)
    config = ExecutionModel.model_validate(model)
    ledger = Ledger(D(cash), "USDT", specs, config)
    return ExecutionSimulator(config, specs, ledger, require_risk_approval=approval), ledger


def order(
    order_id: str = "o1",
    side: str = "buy",
    kind: str = "market",
    quantity: str = "1",
    *,
    key: str = ASSET,
    at: datetime = T,
    **extra: object,
) -> Order:
    venue, market, instrument = key.split("|")
    data: dict[str, object] = {
        "order_id": order_id,
        "venue": venue,
        "market": market,
        "instrument": instrument,
        "side": side,
        "type": kind,
        "quantity": D(quantity),
        "submitted_at": at,
    }
    return Order.model_validate(data | extra)


def costs_free(**update: object) -> dict[str, object]:
    base: dict[str, object] = {
        "half_spread_rate": D(0),
        "slippage_rate": D(0),
        "impact_rate": D(0),
        "taker_fee_rate": D(0),
        "maker_fee_rate": D(0),
    }
    return base | update


# --- market orders, costs, latency ------------------------------------------------------


def test_market_order_waits_for_the_next_bar_and_pays_every_cost() -> None:
    sim, ledger = make()
    assert sim.submit(order(quantity="1")).status == "working"
    assert sim.on_bar(ASSET, bar(0)) == ()  # starts before activation: unknown path
    (fill,) = sim.on_bar(ASSET, bar(1, "100", "101", "99", "100", volume="1000"))
    # open 100, move = 0.0005 + 0.0005 + 0.1 * (1 / 1000) = 0.0011 -> 100.11
    assert fill.price == D("100.11") and fill.reference_price == D(100)
    assert fill.liquidity == "taker" and fill.fee == D("100.11") * D("0.001")
    assert fill.filled_at == T + FIVE * 2 and fill.known_at == fill.filled_at + timedelta(seconds=2)
    assert fill.slippage_cost == D("0.11")
    assert ledger.cash == D(10000) - D("100.11") - D("0.10011")
    assert ledger.quantity(ASSET) == D(1)
    report = sim.report("o1")
    assert report.status == "filled" and report.average_price == D("100.11")


def test_buy_rounds_up_and_sell_rounds_down_to_the_tick() -> None:
    sim, _ = make(**costs_free(slippage_rate=D("0.00004")))
    sim.submit(order("b", "buy"))
    (buy,) = sim.on_bar(ASSET, bar(1, "100.003"))
    assert buy.price == D("100.01")  # 100.007 -> ceiling to the next tick
    sim.submit(order("s", "sell", at=after(1)))
    (sell,) = sim.on_bar(ASSET, bar(3, "100.003", "101", "99"))
    assert sell.price == D("99.99")  # 99.999 -> floor


def test_visible_book_widens_spread_and_caps_size_but_never_guarantees_a_fill() -> None:
    sim, _ = make(**costs_free(max_book_share=D("0.1")))
    wide = book(ASSET, spread="0.01", depth="500").model_copy(
        update={"observed_at": T, "available_at": T}
    )
    sim.submit(order(quantity="2"))
    (fill,) = sim.on_bar(ASSET, bar(1), wide)
    assert fill.quantity == D("0.5")  # 10 % of 500 quote / 100
    assert fill.price == D("100.5")  # half of the 1 % spread
    late = wide.model_copy(update={"available_at": T + FIVE * 2 + timedelta(seconds=1)})
    fills = sim.on_bar(ASSET, bar(2), late)  # the book is not yet visible at the open
    assert fills[0].quantity == D("1.5") and fills[0].price == D(100)


def test_participation_cap_is_shared_and_remainder_carries_over() -> None:
    sim, ledger = make(**costs_free(max_participation=D("0.1")))
    sim.submit(order("a", quantity="30"))
    sim.submit(order("b", quantity="30"))
    first = sim.on_bar(ASSET, bar(1, volume="400"))  # cap 40 for the whole bar
    assert [f.quantity for f in first] == [D(30), D(10)]
    assert sim.report("a").status == "filled"
    assert sim.report("b").status == "partially_filled" and sim.report("b").remaining == D(20)
    second = sim.on_bar(ASSET, bar(2, volume="400"))
    assert [f.quantity for f in second] == [D(20)]
    assert ledger.quantity(ASSET) == D(60)


def test_ioc_cancels_what_the_bar_could_not_fill_and_zero_volume_never_fills() -> None:
    sim, _ = make(**costs_free())
    sim.submit(order("i", quantity="30", time_in_force="ioc"))
    (fill,) = sim.on_bar(ASSET, bar(1, volume="100"))
    assert fill.quantity == D(10)
    report = sim.report("i")
    assert report.status == "canceled" and report.events[-1].reason == "ioc_remainder"
    sim.submit(order("z", at=after(1)))
    assert sim.on_bar(ASSET, bar(3, volume="0")) == ()
    assert sim.report("z").status == "working"


# --- limit orders and queue uncertainty -------------------------------------------------


def test_limit_touch_is_not_a_fill_but_trading_through_is() -> None:
    sim, _ = make(**costs_free())
    sim.submit(order("l", "buy", "limit", limit_price=D("99")))
    assert sim.on_bar(ASSET, bar(1, "100", "101", "99")) == ()  # touched exactly
    assert sim.report("l").queue_blocked_bars == 1
    (fill,) = sim.on_bar(ASSET, bar(2, "100", "101", "98.5"))
    assert fill.price == D(99) and fill.liquidity == "maker" and "traded_through" in fill.notes


def test_limit_never_fills_better_than_its_price_even_when_the_bar_gaps_through() -> None:
    sim, _ = make(**costs_free())
    sim.submit(order("l", "buy", "limit", limit_price=D("100")))
    (fill,) = sim.on_bar(ASSET, bar(1, "90", "95", "89"))
    assert fill.price == D(100) and fill.liquidity == "taker"
    assert "marketable_limit" in fill.notes


def test_sell_limit_needs_penetration_above_the_price() -> None:
    sim, ledger = make(cash="1000")
    sim.submit(order("b", quantity="1"))
    sim.on_bar(ASSET, bar(1))
    sim.submit(order("s", "sell", "limit", limit_price=D("105"), at=after(1)))
    assert sim.on_bar(ASSET, bar(3, "100", "105.005", "99")) == ()  # below 105 * 1.0001
    (fill,) = sim.on_bar(ASSET, bar(4, "100", "105.02", "99"))
    assert fill.price == D(105) and ledger.quantity(ASSET) == 0


# --- stops, gaps and the ambiguous candle -----------------------------------------------


def test_stop_triggers_in_range_and_fills_at_the_open_on_a_gap() -> None:
    sim, ledger = make(cash="1000", **costs_free())
    sim.submit(order("b"))
    sim.on_bar(ASSET, bar(1))
    sim.submit(order("s1", "sell", "stop", stop_price=D(95), at=after(1)))
    assert sim.on_bar(ASSET, bar(3, "100", "101", "96")) == ()
    (fill,) = sim.on_bar(ASSET, bar(4, "100", "101", "94"))
    assert fill.price == D(95) and "stop_triggered" in fill.notes
    sim.submit(order("b2", at=after(4)))
    sim.on_bar(ASSET, bar(6))
    sim.submit(order("s2", "sell", "stop", stop_price=D(95), at=after(6)))
    (gap,) = sim.on_bar(ASSET, bar(8, "90", "92", "88"))  # opens below the stop
    assert gap.price == D(90) and gap.reference_price == D(90)
    assert ledger.quantity(ASSET) == 0


def test_stop_remainder_after_a_partial_trigger_keeps_behaving_as_market() -> None:
    sim, ledger = make(cash="1000", **costs_free(max_participation=D("0.01")))
    sim.submit(order("b", quantity="4"))
    for index in (1, 2):
        sim.on_bar(ASSET, bar(index, volume="200"))
    sim.submit(order("s", "sell", "stop", quantity="4", stop_price=D(95), at=after(2)))
    (first,) = sim.on_bar(ASSET, bar(4, "100", "101", "94", volume="200"))
    (second,) = sim.on_bar(ASSET, bar(5, "97", "99", "96", volume="200"))  # no new touch
    assert first.quantity == D(2) == second.quantity and second.price == D(97)
    assert ledger.quantity(ASSET) == 0


def bracket(sim: ExecutionSimulator, key: str = ASSET) -> None:
    sim.submit(order("e", quantity="1", key=key))
    common = {"quantity": "1", "key": key, "reduce_only": True, "parent_id": "e"}
    sim.submit(order("stop", "sell", "stop", stop_price=D(95), oco_group="g", **common))
    sim.submit(order("target", "sell", "limit", limit_price=D(110), oco_group="g", **common))


def test_stop_and_target_in_one_candle_resolve_against_the_portfolio() -> None:
    wide = bar(1, "100", "112", "94")  # reaches both references inside one candle
    outcomes = {}
    for policy in ("adverse", "favorable"):
        sim, ledger = make(**costs_free(intrabar=policy))
        bracket(sim)
        sim.on_bar(ASSET, wide)
        outcomes[policy] = (sim.report("stop").status, sim.report("target").status, ledger.cash)
    assert outcomes["adverse"][:2] == ("filled", "canceled")
    assert outcomes["favorable"][:2] == ("canceled", "filled")
    assert outcomes["adverse"][2] < outcomes["favorable"][2]


def test_adverse_policy_never_lets_a_child_target_act_in_the_entry_bar() -> None:
    sim, _ = make(**costs_free())
    bracket(sim)
    sim.on_bar(ASSET, bar(1, "100", "112", "99"))  # target reachable, stop not
    assert sim.report("target").filled == 0 and sim.report("target").status == "working"
    (fill,) = sim.on_bar(ASSET, bar(2, "100", "112", "99"))
    assert fill.order_id == "target" and sim.report("stop").status == "canceled"


def test_child_orders_wait_for_the_parent_and_die_with_it() -> None:
    sim, _ = make(**costs_free())
    bracket(sim)
    assert sim.report("stop").status == "pending"
    sim.cancel("e", T)  # takes effect after the latency, before the first eligible bar
    sim.on_bar(ASSET, bar(1))
    assert sim.report("e").status == "canceled"
    assert sim.report("stop").events[-1].reason == "parent_canceled"
    assert sim.report("target").status == "canceled"


def test_a_child_of_a_refused_or_unknown_parent_is_rejected() -> None:
    sim, _ = make(**costs_free())
    refused = sim.submit(order("e", quantity="0.0015"))
    assert refused.status == "rejected"
    child = order("c", "sell", "stop", stop_price=D(95), reduce_only=True, parent_id="e")
    assert sim.submit(child).events[-1].reason == "parent_unknown"
    orphan = order("o", "sell", "stop", stop_price=D(95), reduce_only=True, parent_id="zz")
    assert sim.submit(orphan).events[-1].reason == "parent_unknown"


def test_partial_entry_is_exited_by_the_child_and_the_remainder_is_withdrawn() -> None:
    sim, ledger = make(**costs_free(max_participation=D("0.1")))
    sim.submit(order("e", quantity="4"))
    exit_order = order(
        "stop", "sell", "stop", quantity="4", stop_price=D(95), reduce_only=True, parent_id="e"
    )
    sim.submit(exit_order)
    sim.on_bar(ASSET, bar(1, volume="20"))  # only 2 of 4 fill
    assert ledger.quantity(ASSET) == D(2)
    sim.on_bar(ASSET, bar(2, "100", "101", "90", volume="1000"))
    assert ledger.quantity(ASSET) == 0
    entry = sim.report("e")
    assert entry.status == "canceled" and entry.events[-1].reason == "protective_exit"


# --- cancel race, expiry, validation, idempotency ---------------------------------------


def test_cancel_takes_effect_after_the_latency_and_can_lose_the_race() -> None:
    sim, _ = make(**costs_free(latency=timedelta(minutes=1)))
    for name in ("early", "late"):
        sim.submit(order(name, "buy", "limit", limit_price=D(100)))
    sim.cancel("early", T + timedelta(minutes=3))  # effective at T + 4 min, before bar 1
    sim.cancel("late", T + timedelta(minutes=4, seconds=30))  # effective after bar 1 opens
    sim.on_bar(ASSET, bar(1, "100", "101", "99"))
    assert sim.report("early").status == "canceled" and sim.report("early").filled == 0
    assert sim.report("late").status == "filled"


def test_orders_expire_when_a_bar_opens_after_their_expiry() -> None:
    sim, _ = make(**costs_free())
    sim.submit(order("e", "buy", "limit", limit_price=D(50), expires_at=T + FIVE * 2))
    sim.on_bar(ASSET, bar(1))
    assert sim.report("e").status == "working"
    sim.on_bar(ASSET, bar(2))
    assert sim.report("e").status == "expired"


@pytest.mark.parametrize(
    ("extra", "reason"),
    [
        ({"limit_price": D("100.005"), "kind": "limit"}, "tick_violation"),
        ({"quantity": "0.0015"}, "lot_violation"),
        ({"quantity": "0.001", "kind": "limit", "limit_price": D(100)}, "below_min_notional"),
        ({"expires_at": T}, "expiry_not_after_submission"),
    ],
)
def test_orders_that_break_the_instrument_rules_are_rejected_with_a_reason(
    extra: dict[str, object], reason: str
) -> None:
    sim, ledger = make()
    report = sim.submit(order(**extra))  # type: ignore[arg-type]
    assert report.status == "rejected" and report.events[-1].reason == reason
    assert ledger.quantity(ASSET) == 0


def test_disabled_types_and_unknown_instruments_are_rejected() -> None:
    sim, _ = make(enabled_types=("market",))
    assert sim.submit(order("l", "buy", "limit", limit_price=D(99))).events[-1].reason == (
        "type_disabled"
    )
    other = order("x", key="synthetic|spot|ETHUSDT")
    assert sim.submit(other).events[-1].reason == "spec_missing"


def test_a_limit_that_would_cross_a_resting_opposite_limit_is_a_self_cross() -> None:
    sim, _ = make(cash="1000")
    sim.submit(order("b", "buy", "limit", limit_price=D(100)))
    report = sim.submit(order("s", "sell", "limit", limit_price=D(99)))
    assert report.status == "rejected" and report.events[-1].reason == "self_cross"
    assert sim.submit(order("s2", "sell", "limit", limit_price=D(101))).status == "working"


def test_submission_is_idempotent_and_a_changed_order_is_refused() -> None:
    sim, _ = make()
    first = sim.submit(order())
    assert sim.submit(order()) == first
    with pytest.raises(SimulationError, match="other content"):
        sim.submit(order(quantity="2"))
    with pytest.raises(SimulationError, match="unknown order"):
        sim.cancel("nope", T)


def test_the_clock_and_bar_order_cannot_go_backwards() -> None:
    sim, _ = make()
    sim.on_bar(ASSET, bar(3))
    with pytest.raises(SimulationError, match="backwards"):
        sim.submit(order(at=T))
    with pytest.raises(SimulationError, match="increasing"):
        sim.on_bar(ASSET, bar(3))
    with pytest.raises(SimulationError, match="no instrument spec"):
        sim.on_bar("synthetic|spot|ETHUSDT", bar(4))


def test_order_contract_requires_coherent_prices() -> None:
    for extra in (
        {"kind": "limit"},
        {"limit_price": D(1)},
        {"kind": "stop", "limit_price": D(1)},
        {"parent_id": "o1", "reduce_only": True},
        {"time_in_force": "ioc", "expires_at": T + FIVE},
        {"parent_id": "p"},
    ):
        with pytest.raises(ValidationError):
            order(**extra)  # type: ignore[arg-type]
    with pytest.raises(ValidationError):
        order(quantity="0")
    with pytest.raises(ValidationError):
        order(at=datetime(2026, 1, 1))  # naive timestamp


def test_model_refuses_touch_fills_and_inverted_margins() -> None:
    with pytest.raises(ValidationError):
        ExecutionModel(limit_penetration_rate=D(0))
    with pytest.raises(ValidationError):
        ExecutionModel(maintenance_margin_rate=D("0.2"))
    with pytest.raises(ValidationError):
        ExecutionModel(slippage_rate=D("0.5"), max_participation=D(2))
    assert not ExecutionModel(intrabar="favorable").conservative


# --- cash, positions and the ledger -----------------------------------------------------


def test_cash_limits_the_fill_and_short_selling_spot_is_refused() -> None:
    sim, ledger = make(cash="250", **costs_free())
    sim.submit(order(quantity="5"))
    (fill,) = sim.on_bar(ASSET, bar(1, volume="100000"))
    assert fill.quantity == D("2.5") and ledger.cash == 0
    sim.submit(order("sell", "sell", quantity="9", at=after(1)))
    (sold,) = sim.on_bar(ASSET, bar(3, volume="100000"))
    assert sold.quantity == D("2.5") and ledger.quantity(ASSET) == 0
    sim.submit(order("short", "sell", quantity="1", at=after(3)))
    sim.on_bar(ASSET, bar(5))
    assert sim.report("short").events[-1].reason == "short_not_permitted"
    assert ledger.cash >= 0 and ledger.quantity(ASSET) == 0


def test_asset_round_trip_realizes_pnl_and_costs_exactly() -> None:
    sim, ledger = make(cash="1000", **costs_free(taker_fee_rate=D("0.001")))
    sim.submit(order("b", quantity="2"))
    sim.on_bar(ASSET, bar(1, "100"))
    sim.submit(order("s", "sell", quantity="2", at=after(1)))
    sim.on_bar(ASSET, bar(3, "110", "111", "109"))
    assert ledger.quantity(ASSET) == 0 and ledger.realized == D(20)
    assert ledger.fees == D("0.2") + D("0.22")
    assert ledger.cash == D(1000) + D(20) - D("0.42")
    assert ledger.reconcile().ok


def test_average_cost_is_exact_and_flip_opens_at_the_fill_price() -> None:
    ledger = Ledger(D(1000), "USDT", (margin_spec(),), ExecutionModel())

    def fill(name: str, side: str, quantity: str, price: str, minutes: int) -> None:
        ledger.apply_fill(
            Fill(
                fill_id=name,
                order_id=name,
                venue="synthetic",
                market="usd-m",
                instrument="BTCUSDT",
                side=side,  # type: ignore[arg-type]
                quantity=D(quantity),
                price=D(price),
                reference_price=D(price),
                liquidity="taker",
                fee=D(0),
                filled_at=T + timedelta(minutes=minutes),
                known_at=T + timedelta(minutes=minutes, seconds=1),
                bar_open_at=T + timedelta(minutes=minutes - 1),
                model_fingerprint="0" * 64,
            )
        )

    fill("a", "buy", "1", "100", 1)
    fill("b", "buy", "2", "103", 2)
    assert ledger.average(MARGIN) == D("102")
    fill("c", "sell", "1", "105", 3)
    assert ledger.realized == D(3) and ledger.average(MARGIN) == D(102)
    fill("d", "sell", "4", "100", 4)  # closes 2 at a loss, flips to short 2
    assert ledger.realized == D(3) + D(-4) and ledger.quantity(MARGIN) == D(-2)
    assert ledger.average(MARGIN) == D(100)
    assert ledger.cash == D(1000) + ledger.realized
    assert ledger.reconcile().ok


def test_posting_is_idempotent_and_conflicting_content_or_old_time_is_refused() -> None:
    sim, ledger = make(cash="1000")
    sim.submit(order(quantity="1"))
    (fill,) = sim.on_bar(ASSET, bar(1))
    cash = ledger.cash
    assert ledger.apply_fill(fill) is ledger.apply_fill(fill)
    assert ledger.cash == cash and len(ledger.entries) == 1
    with pytest.raises(LedgerError, match="different content"):
        ledger.apply_fill(fill.model_copy(update={"price": fill.price + 1}))
    older = fill.model_copy(update={"fill_id": "late", "filled_at": fill.filled_at - FIVE})
    with pytest.raises(LedgerError, match="time ordered"):
        ledger.apply_fill(older)


def test_funding_follows_the_sign_convention_and_skips_unheld_positions() -> None:
    sim, ledger = make(MARGIN, "1000", **costs_free(initial_margin_rate=D("0.5")))
    sim.submit(order("long", quantity="2", key=MARGIN))
    sim.on_bar(MARGIN, bar(1))
    funding_time = T + FIVE * 3

    def event(name: str, rate: str, at: datetime = funding_time) -> FundingEvent:
        return FundingEvent(
            event_id=name,
            venue="synthetic",
            market="usd-m",
            instrument="BTCUSDT",
            funding_time=at,
            rate=D(rate),
            mark_price=D(100),
            known_at=at + timedelta(seconds=1),
        )

    paid = ledger.apply_funding(event("f1", "0.001"))
    assert paid is not None and paid.funding == D("-0.2") and ledger.cash == D("999.8")
    again = ledger.apply_funding(event("f1", "0.001"))
    assert again is paid and ledger.funding == D("-0.2")
    received = ledger.apply_funding(event("f2", "-0.001", funding_time + FIVE))
    assert received is not None and received.funding == D("0.2")
    # opened exactly at the funding instant, the position does not pay it
    assert ledger.apply_funding(event("f0", "0.001", T + FIVE * 2)) is None
    spot = event("x", "0.01").model_copy(update={"market": "spot"})
    with pytest.raises(LedgerError, match="margin"):
        Ledger(D(10), "USDT", (asset_spec(),), ExecutionModel()).apply_funding(spot)
    with pytest.raises(ValidationError):
        event("bad", "1.5")
    assert ledger.reconcile().ok


def test_margin_limits_new_exposure_and_liquidation_follows_the_declared_model() -> None:
    sim, ledger = make(
        MARGIN,
        "100",
        **costs_free(initial_margin_rate=D("0.1"), maintenance_margin_rate=D("0.05")),
    )
    sim.submit(order("big", quantity="500", key=MARGIN))
    (fill,) = sim.on_bar(MARGIN, bar(1, volume="100000"))
    assert fill.quantity == D(10)  # 100 equity / (0.1 margin * 100 price)
    valuation = ledger.valuation({MARGIN: D(100)}, T)
    assert valuation.free_margin == 0 and valuation.leverage == D(10)
    sim.submit(
        order(
            "stopper", "sell", "limit", quantity="10", key=MARGIN, limit_price=D(500), at=after(1)
        )
    )
    # a 5 % adverse move to 94 puts equity (40) below maintenance (47)
    sim.on_bar(MARGIN, bar(3, "100", "100", "94", "94", volume="100000"))
    assert len(sim.liquidations) == 1 and ledger.quantity(MARGIN) == 0
    assert sim.report("stopper").events[-1].reason == "liquidated"
    assert ledger.reconcile().ok
    assert sim.liquidations[0].note is not None and "not an exchange" in sim.liquidations[0].note


def test_reduce_only_orders_never_open_or_flip_a_position() -> None:
    sim, ledger = make(MARGIN, "1000", **costs_free())
    report = sim.submit(order("r", "sell", key=MARGIN, reduce_only=True))
    assert report.events[-1].reason == "reduce_only_without_position"
    sim.submit(order("b", quantity="1", key=MARGIN))
    sim.on_bar(MARGIN, bar(1))
    sim.submit(order("r2", "sell", quantity="3", key=MARGIN, reduce_only=True, at=after(1)))
    (fill,) = sim.on_bar(MARGIN, bar(3))
    assert fill.quantity == D(1) and ledger.quantity(MARGIN) == 0
    assert sim.report("r2").status == "partially_filled"


def test_reconciliation_detects_a_tampered_balance() -> None:
    sim, ledger = make(cash="1000")
    sim.submit(order("b"))
    sim.on_bar(ASSET, bar(1))
    assert ledger.reconcile().ok
    ledger.cash += D(1)
    result = ledger.reconcile()
    assert not result.ok and any("cash" in issue for issue in result.issues)


def test_portfolio_export_is_read_back_by_the_risk_engine() -> None:
    sim, ledger = make(MARGIN, "10000", **costs_free())
    sim.submit(order("b", quantity="4", key=MARGIN))
    sim.on_bar(MARGIN, bar(1))
    marks = {MARGIN: D(103)}
    portfolio = ledger.portfolio(marks, T + FIVE * 2 + timedelta(seconds=2))
    assert isinstance(portfolio, Portfolio) and portfolio.peak_equity == D(10012)
    assert portfolio.positions[0].quantity == D(4)
    assert ledger.valuation(marks, T).equity == D(10012)
    assert ledger.observe({MARGIN: D(90)}, T).equity == D(9960)
    assert ledger.peak == D(10012)  # the high-water mark never falls


# --- Risk Engine integration -------------------------------------------------------------


def approved() -> tuple[StrategyDecision, RiskDecision, ExecutionSimulator, Ledger]:
    signal = intent()
    decision = run(signal)
    assert decision.outcome == "approve"
    config = ExecutionModel(**costs_free())  # type: ignore[arg-type]
    specs = (margin_spec(),)
    ledger = Ledger(D(10000), "USDT", specs, config)
    return signal, decision, ExecutionSimulator(config, specs, ledger), ledger


def test_orders_need_a_registered_risk_approval_and_stay_inside_it() -> None:
    signal, decision, sim, ledger = approved()

    def entry(prefix: str) -> Order:
        return bracket_from_decision(decision, signal, prefix=prefix, submitted_at=T)[0]

    assert sim.submit(entry("a")).events[-1].reason == "risk_approval_missing"
    sim.register_approval(decision)
    sim.register_approval(decision)  # idempotent
    assert sim.submit(entry("b")).status == "working"
    assert sim.submit(entry("c")).events[-1].reason == "exceeds_approval"
    wrong_side = entry("d").model_copy(update={"side": "sell"})
    assert sim.submit(wrong_side).events[-1].reason == "risk_approval_missing"
    assert ledger.quantity(MARGIN) == 0


def test_bracket_runs_against_a_risk_decision_and_loses_no_more_than_budgeted() -> None:
    signal, decision, sim, ledger = approved()
    sim.register_approval(decision)
    orders = bracket_from_decision(decision, signal, prefix="x", submitted_at=T, entry="market")
    assert [sim.submit(item).status for item in orders] == ["working", "pending", "pending"]
    sim.on_bar(MARGIN, bar(1, "100", "101", "94", "95"))  # entry at 100, stop at 95
    assert ledger.quantity(MARGIN) == 0 and ledger.realized < 0
    assert decision.sizing is not None and -ledger.realized <= decision.sizing.risk_budget
    assert sim.report("x:stop").status == "filled" and sim.report("x:target").status == "canceled"
    assert ledger.reconcile().ok


def test_refused_decisions_do_not_authorize_orders_and_mismatches_are_refused() -> None:
    signal, decision, sim, _ = approved()
    refused = run(intent(entry="100", stop="95", target="101"))  # reward-to-risk below one
    assert refused.outcome == "reject"
    with pytest.raises(SimulationError, match="only an approved"):
        sim.register_approval(refused)
    with pytest.raises(SimulationError, match="only an approved"):
        bracket_from_decision(refused, signal, prefix="r", submitted_at=T)
    other = intent(entry="200", stop="190", target="220")
    with pytest.raises(SimulationError, match="does not belong"):
        bracket_from_decision(decision, other, prefix="r", submitted_at=T)


def test_the_ledger_portfolio_is_what_the_next_risk_evaluation_reads() -> None:
    config = ExecutionModel(**costs_free())  # type: ignore[arg-type]
    specs = (margin_spec(),)
    ledger = Ledger(D(10000), "USDT", specs, config)
    sim = ExecutionSimulator(config, specs, ledger, require_risk_approval=False)
    start = T - FIVE * 8
    sim.submit(order("b", quantity="4", key=MARGIN, at=start))
    sim.on_bar(MARGIN, bar(-7))  # fills inside the hour before the cutoff
    portfolio = ledger.portfolio({MARGIN: D(100)}, T)
    decision = run(intent(), book_state=portfolio)
    assert decision.portfolio_fingerprint == portfolio.fingerprint()
    assert decision.outcome != "abstain" and portfolio.positions[0].quantity == D(4)


# --- replay feed, determinism, sensitivity and invariants --------------------------------


def test_bar_feed_hands_over_each_known_bar_once_and_in_order() -> None:
    data = dataset(full(BTC, 10), mode="reconstructed")
    engine = replay(data)
    sim, _ = make()
    feed = BarFeed({BTC: ASSET}, window=4)
    seen: list[datetime] = []
    original = sim.on_bar

    def spy(series: str, candle: IndicatorBar, book=None):  # type: ignore[no-untyped-def]
        seen.append(candle.open_at)
        return original(series, candle, book)

    sim.on_bar = spy  # type: ignore[method-assign]
    for minutes in (3, 6, 9):
        engine.advance_to(T0 + timedelta(minutes=minutes, seconds=5))
        feed.pump(engine.view(), sim)
    assert len(seen) == 9 and seen == sorted(set(seen))
    late = replay(data)
    skipping = BarFeed({BTC: ASSET}, window=2)
    late.advance_to(T0 + timedelta(minutes=3, seconds=5))
    skipping.pump(late.view(), make()[0])
    late.advance_to(T0 + timedelta(minutes=12))
    with pytest.raises(SimulationError, match="window too small"):
        skipping.pump(late.view(), make()[0])


def scenario(model: ExecutionModel) -> D:
    ledger = Ledger(D(10000), "USDT", (margin_spec(),), model)
    sim = ExecutionSimulator(model, (margin_spec(),), ledger, require_risk_approval=False)
    bracket(sim, MARGIN)
    sim.on_bar(MARGIN, bar(1, "100", "112", "94"))
    sim.on_bar(MARGIN, bar(2, "100", "112", "94"))
    return ledger.valuation({MARGIN: D(100)}, T).equity


def test_runs_are_reproducible_and_the_sensitivity_reports_the_intrabar_spread() -> None:
    prints = []
    for _ in range(2):
        sim, ledger = make(MARGIN, "10000", **costs_free())
        bracket(sim, MARGIN)
        sim.on_bar(MARGIN, bar(1, "100", "112", "94"))
        prints.append((sim.fingerprint(), ledger.fingerprint()))
    assert prints[0] == prints[1]
    report = run_sensitivity(
        {
            "adverse": ExecutionModel(**costs_free()),  # type: ignore[arg-type]
            "favorable": ExecutionModel(**costs_free(), intrabar="favorable"),  # type: ignore[arg-type]
        },
        scenario,
    )
    assert report.conservative_value == report.low == D(9995)
    assert report.high == D(10010) and report.spread == D(15)
    with pytest.raises(ValueError, match="conservative"):
        run_sensitivity({"f": ExecutionModel(intrabar="favorable")}, scenario)


def test_fills_carry_the_model_and_policy_that_produced_them() -> None:
    sim, _ = make(intrabar="favorable")
    sim.submit(order())
    (fill,) = sim.on_bar(ASSET, bar(1))
    assert "intrabar:favorable" in fill.notes
    assert fill.model_fingerprint == ExecutionModel(intrabar="favorable").fingerprint()


@settings(max_examples=60, deadline=None)
@given(
    st.lists(
        st.tuples(
            st.sampled_from(["buy", "sell"]),
            st.sampled_from(["market", "limit", "stop"]),
            st.integers(1, 50),
            st.integers(90, 110),
            st.integers(-6, 6),
            st.integers(1, 20),
        ),
        min_size=1,
        max_size=14,
    ),
    st.sampled_from([ASSET, MARGIN]),
)
def test_random_flows_keep_every_accounting_invariant(
    flow: list[tuple[str, str, int, int, int, int]], key: str
) -> None:
    sim, ledger = make(key, "5000")
    price = D(100)
    for index, (side, kind, units, level, drift, volume) in enumerate(flow):
        extra: dict[str, object] = {}
        if kind == "limit":
            extra["limit_price"] = D(level)
        if kind == "stop":
            extra["stop_price"] = D(level)
        moment = T if index == 0 else T + FIVE * (2 * index) + timedelta(seconds=2)
        report = sim.submit(
            order(f"o{index}", side, kind, str(D(units) / 10), key=key, at=moment, **extra)
        )
        assert report.status in ("working", "rejected")
        price = max(D(60), price + D(drift))
        candle = bar(
            2 * index + 1, str(price), str(price + 3), str(price - 3), str(price), str(volume * 50)
        )
        sim.on_bar(key, candle)
        if key == ASSET:
            assert ledger.cash >= 0 and ledger.quantity(key) >= 0
    assert ledger.reconcile().ok
    for rep in sim.reports():
        assert rep.filled <= rep.order.quantity
        assert rep.filled + rep.remaining <= rep.order.quantity


# --- regressions from the independent review ---------------------------------------------


def test_reduce_only_orders_do_not_return_approval_they_never_consumed() -> None:
    signal, decision, sim, ledger = approved()
    sim.register_approval(decision)
    entry = bracket_from_decision(decision, signal, prefix="a", submitted_at=T, entry="market")[0]
    sim.submit(entry)
    sim.on_bar(MARGIN, bar(1))
    quantity = ledger.quantity(MARGIN)
    exit_order = order(
        "x", "sell", "limit", str(quantity), key=MARGIN, limit_price=D(200), reduce_only=True,
        risk_decision_id=decision.decision_id, at=after(1),
    )  # fmt: skip
    sim.submit(exit_order)
    sim.cancel("x", after(1))
    sim.on_bar(MARGIN, bar(3))
    again = bracket_from_decision(decision, signal, prefix="b", submitted_at=after(3))[0]
    assert sim.submit(again).events[-1].reason == "exceeds_approval"


def test_an_approval_cannot_be_used_before_the_decision_exists() -> None:
    signal, decision, sim, _ = approved()
    sim.register_approval(decision)
    early = bracket_from_decision(decision, signal, prefix="e", submitted_at=T - FIVE)[0]
    assert sim.submit(early).events[-1].reason == "approval_not_yet_known"


def test_a_partial_oco_leg_keeps_the_other_leg_protecting_what_is_left() -> None:
    sim, ledger = make(**costs_free(max_participation=D("0.1")))
    sim.submit(order("e", quantity="10"))
    sim.on_bar(ASSET, bar(1, volume="1000"))
    common = {"quantity": "10", "reduce_only": True, "oco_group": "g", "at": after(1)}
    sim.submit(order("stop", "sell", "stop", stop_price=D(95), **common))
    sim.submit(order("target", "sell", "limit", limit_price=D(110), **common))
    sim.on_bar(ASSET, bar(3, "100", "112", "99", volume="40"))  # target fills 4 of 10
    assert sim.report("target").status == "partially_filled"
    assert sim.report("stop").status == "working"
    sim.on_bar(ASSET, bar(4, "98", "99", "80", volume="1000"))
    assert ledger.quantity(ASSET) == 0 and sim.report("stop").status == "partially_filled"


def test_a_costed_price_never_breaks_the_cash_or_margin_cap() -> None:
    sim, ledger = make(cash="1000")  # default costs: price above the reference
    sim.submit(order("a", quantity="9.99"))
    (fill,) = sim.on_bar(ASSET, bar(1, volume="100000"))
    assert ledger.cash >= 0 and fill.quantity < D("9.99")
    sim2, ledger2 = make(MARGIN, "1000")
    sim2.submit(order("m", quantity="99", key=MARGIN))
    sim2.on_bar(MARGIN, bar(1, volume="100000"))
    assert ledger2.valuation({MARGIN: D(100)}, T).free_margin >= 0
    assert ledger.reconcile().ok and ledger2.reconcile().ok


def test_a_wick_can_liquidate_under_the_adverse_policy_only() -> None:
    results = {}
    for policy in ("adverse", "favorable"):
        sim, ledger = make(MARGIN, "10000", **costs_free(intrabar=policy))
        sim.submit(order("b", quantity="1000", key=MARGIN))
        sim.on_bar(MARGIN, bar(1, volume="1000000"))
        sim.on_bar(MARGIN, bar(2, "100", "100", "85", "95", volume="1000000"))
        results[policy] = len(sim.liquidations)
    assert results == {"adverse": 1, "favorable": 0}


def test_reconcile_catches_a_forged_average_and_posting_checks_every_field() -> None:
    sim, ledger = make(MARGIN, "1000", **costs_free())
    sim.submit(order("b", quantity="2", key=MARGIN))
    (fill,) = sim.on_bar(MARGIN, bar(1))
    ledger._positions[MARGIN].average = D(50)
    assert not ledger.reconcile().ok
    ledger._positions[MARGIN].average = D(100)
    assert ledger.reconcile().ok
    with pytest.raises(LedgerError, match="different content"):
        ledger.apply_fill(fill.model_copy(update={"liquidity": "maker"}))


def test_funding_replay_is_idempotent_after_the_position_changes() -> None:
    sim, ledger = make(MARGIN, "1000", **costs_free())
    sim.submit(order("b", quantity="2", key=MARGIN))
    sim.on_bar(MARGIN, bar(1))
    event = FundingEvent(
        event_id="f", venue="synthetic", market="usd-m", instrument="BTCUSDT",
        funding_time=T + FIVE * 3, rate=D("0.001"), mark_price=D(100),
        known_at=T + FIVE * 3 + timedelta(seconds=1),
    )  # fmt: skip
    first = ledger.apply_funding(event)
    sim.submit(order("s", "sell", quantity="2", key=MARGIN, at=after(3)))
    sim.on_bar(MARGIN, bar(5))
    assert ledger.quantity(MARGIN) == 0 and ledger.apply_funding(event) is first


def test_a_second_cancel_does_not_postpone_the_first() -> None:
    sim, _ = make(**costs_free(latency=timedelta(minutes=1)))
    sim.submit(order("a", "buy", "limit", limit_price=D(100)))
    sim.cancel("a", T + timedelta(minutes=1))
    sim.cancel("a", T + timedelta(minutes=4))
    sim.on_bar(ASSET, bar(1, "100", "101", "99"))
    assert sim.report("a").status == "canceled"


@pytest.mark.parametrize(
    ("direction", "stop", "target", "worst", "cases"),
    [
        ("long", "95", "110", D(101), (("101", "filled"), ("101.5", "canceled"))),
        ("short", "105", "90", D(99), (("99", "filled"), ("98.5", "canceled"))),
    ],
)
def test_price_protection_cancels_a_market_entry_that_gaps_past_the_sized_price(
    direction: str, stop: str, target: str, worst: D, cases: tuple[tuple[str, str], ...]
) -> None:
    signal = intent(direction, stop=stop, target=target)
    decision = run(signal, policy=RiskPolicy(entry_gap_rate=D("0.01")))
    assert decision.sizing is not None and decision.sizing.max_entry_price == worst
    for open_, status in cases:
        config = ExecutionModel(**costs_free())  # type: ignore[arg-type]
        specs = (margin_spec(),)
        ledger = Ledger(D(10000), "USDT", specs, config)
        sim = ExecutionSimulator(config, specs, ledger)
        sim.register_approval(decision)
        orders = bracket_from_decision(decision, signal, prefix="p", submitted_at=T, entry="market")
        assert orders[0].price_protection == worst
        for item in orders:
            sim.submit(item)
        sim.on_bar(MARGIN, bar(1, open_, "103", "97", "100"))
        report = sim.report("p:entry")
        assert report.status == status
        if status == "canceled":
            assert report.events[-1].reason == "price_protection"
            assert ledger.quantity(MARGIN) == 0 and sim.report("p:stop").status == "canceled"
            # the approval is given back: the same decision can still authorize an entry
            again = bracket_from_decision(
                decision, signal, prefix="q", submitted_at=after(1), entry="market"
            )[0]
            assert sim.submit(again).status == "working"
        else:
            assert ledger.quantity(MARGIN) != 0


def test_price_protection_only_belongs_to_market_entries() -> None:
    base = order("m", "buy", "market", "1", key=MARGIN)
    assert base.price_protection is None
    payload = {**base.model_dump(), "price_protection": D(101)}
    with pytest.raises(ValueError, match="price protection"):
        Order.model_validate({**payload, "type": "limit", "limit_price": D(100)})
    with pytest.raises(ValueError, match="price protection"):
        Order.model_validate({**payload, "reduce_only": True})
