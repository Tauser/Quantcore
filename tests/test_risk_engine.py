"""Synthetic controlled cases for the F4.3 Risk Engine: limits, fail-closed and replay."""

from datetime import UTC, datetime, timedelta
from decimal import Decimal as D
from decimal import localcontext

import pytest
from pydantic import ValidationError

from quantcore.intelligence.evidence import EvidenceInput
from quantcore.quantitative.contracts import SeriesId
from quantcore.quantitative.indicator_types import IndicatorBar
from quantcore.risk import breaker
from quantcore.risk.breaker import BreakerState, initial
from quantcore.risk.contracts import (
    BookState,
    CorrelationReading,
    InstrumentSpec,
    Mark,
    MarketSnapshot,
    Portfolio,
    Position,
    RiskPolicy,
    Volatility,
)
from quantcore.risk.decision import (
    ABSTAIN_REASONS,
    APPROVE_REASONS,
    REJECT_REASONS,
    RiskDecision,
    reason_base,
)
from quantcore.risk.engine import RiskRequest, evaluate
from quantcore.strategy.catalog import TrendFollowing, standard_evidence
from quantcore.strategy.conflicts import ConflictPolicy, resolve
from quantcore.strategy.contracts import (
    CONTEXT,
    Condition,
    FusionRef,
    SimulatedReferences,
    StrategyDecision,
    parameters_hash,
    reference_ratios,
)
from quantcore.strategy.engine import StrategyContext
from quantcore.strategy.registry import default_registry

pytestmark = pytest.mark.synthetic

T = datetime(2026, 1, 1, 12, tzinfo=UTC)
STEP = timedelta(minutes=1)
HORIZON = timedelta(hours=1)
SERIES = SeriesId(
    venue="synthetic",
    market="usd-m",
    instrument="BTCUSDT",
    source="synthetic",
    dataset="controlled-ohlcv-1m",
    version="1",
    unit="USDT",
)
KEY = "synthetic|usd-m|BTCUSDT"
ETH = "synthetic|usd-m|ETHUSDT"
SPOT = "synthetic|spot|BTCUSDT"
POLICY = RiskPolicy(entry_gap_rate=D(0))  # legacy sizing; the gap has its own tests


def intent(
    direction: str = "long",
    entry: str = "100",
    stop: str = "95",
    target: str = "110",
    *,
    score: str = "50",
    market: str = "usd-m",
    instrument: str = "BTCUSDT",
    status: str = "signal",
    valid: timedelta = HORIZON,
    fusion: FusionRef | None = None,
) -> StrategyDecision:
    series = SERIES.model_copy(update={"market": market, "instrument": instrument})
    bars = EvidenceInput(
        series=series, step=STEP, window_start=T - 60 * STEP, window_end=T, available_at=T, count=60
    )
    common = {
        "strategy": "synthetic-intent",
        "strategy_version": "1",
        "parameters": (),
        "parameters_fingerprint": parameters_hash("synthetic-intent", "1", ()),
        "venue": "synthetic",
        "market": market,
        "instrument": instrument,
        "step": STEP,
        "horizon": HORIZON,
        "as_of": T,
        "bars": bars,
        "fusion": fusion,
        "data_quality": "valid",
        "explanation": "synthetic intent",
    }
    if status != "signal":
        return StrategyDecision.model_validate(
            common
            | {
                "status": "no_signal",
                "reason_codes": ("conditions_not_met",),
                "available_at": T,
                "conditions": (Condition(name="c", satisfied=False, detail="d"),),
            }
        )
    risk, reward = reference_ratios(D(entry), D(stop), D(target))
    references = SimulatedReferences(
        entry=D(entry),
        stop=D(stop),
        target=D(target),
        estimated_risk=risk,
        reward_to_risk=reward,
    )
    return StrategyDecision.model_validate(
        common
        | {
            "status": "signal",
            "direction": direction,
            "score": D(score),
            "reason_codes": ("conditions_met",),
            "available_at": T,
            "valid_until": T + valid,
            "references": references,
            "invalidation": ("price_beyond_stop",),
            "conditions": (Condition(name="c", satisfied=True, detail="d"),),
        }
    )


def spec(key: str = KEY, settlement: str = "margin", **update: object) -> InstrumentSpec:
    venue, market, instrument = key.split("|")
    data = {
        "venue": venue,
        "market": market,
        "instrument": instrument,
        "settlement": settlement,
        "tick_size": D("0.01"),
        "lot_size": D("0.001"),
        "min_quantity": D("0.001"),
        "min_notional": D("5"),
        "source": "declared-synthetic",
    }
    return InstrumentSpec.model_validate(data | update)


def _identity(key: str, at: datetime = T) -> dict[str, object]:
    venue, market, instrument = key.split("|")
    return {
        "venue": venue,
        "market": market,
        "instrument": instrument,
        "observed_at": at,
        "available_at": at,
        "source": "synthetic",
    }


def mark(key: str = KEY, price: str = "100", at: datetime = T) -> Mark:
    return Mark.model_validate(_identity(key, at) | {"price": D(price)})


def book(key: str = KEY, spread: str = "0.0002", depth: str = "1000000") -> BookState:
    return BookState.model_validate(
        _identity(key) | {"spread_rate": D(spread), "depth_notional": D(depth)}
    )


def vol(key: str = KEY, value: str = "0.01", horizon: timedelta = HORIZON) -> Volatility:
    return Volatility.model_validate(
        _identity(key) | {"value": D(value), "horizon": horizon, "method": "synthetic"}
    )


def snapshot(*keys: str, settlement: str = "margin", **update: object) -> MarketSnapshot:
    keys = keys or (KEY,)
    data: dict[str, object] = {
        "as_of": T,
        "specs": tuple(spec(k, settlement) for k in keys),
        "marks": tuple(mark(k) for k in keys),
        "books": tuple(book(k) for k in keys),
        "volatilities": tuple(vol(k) for k in keys),
    }
    return MarketSnapshot.model_validate(data | update)


def portfolio(cash: str = "10000", peak: str = "10000", *positions: Position) -> Portfolio:
    return Portfolio(
        as_of=T, currency="USDT", cash=D(cash), peak_equity=D(peak), positions=positions
    )


def position(key: str = KEY, quantity: str = "1", entry: str = "100") -> Position:
    venue, market, instrument = key.split("|")
    return Position(
        venue=venue,
        market=market,
        instrument=instrument,
        quantity=D(quantity),
        entry_price=D(entry),
        opened_at=T - HORIZON,
        reference="synthetic-position",
    )


def run(
    decision: StrategyDecision | None = None,
    *,
    policy: RiskPolicy = POLICY,
    book_state: Portfolio | None = None,
    market: MarketSnapshot | None = None,
    state: BreakerState | None = None,
    as_of: datetime = T,
    **extra: object,
) -> RiskDecision:
    request = RiskRequest(
        as_of=as_of,
        policy=policy,
        portfolio=book_state or portfolio(),
        market=market or snapshot(),
        breaker=state or initial(T - HORIZON),
        intent=decision or intent(),
        **extra,  # type: ignore[arg-type]
    )
    return evaluate(request)


def limit(decision: RiskDecision, name: str) -> tuple[D, D, bool, bool]:
    item = next(item for item in decision.limits if item.name == name)
    return item.limit, item.value, item.passed, item.binding


# --- sizing, rounding and exact limits -------------------------------------------------


def test_approve_sizes_from_risk_budget_with_costs_and_stop_gap() -> None:
    decision = run()
    assert decision.outcome == "approve" and decision.reason_codes == ("within_limits",)
    sizing = decision.sizing
    assert sizing is not None
    with localcontext(CONTEXT):
        stop_fill = D(95) * (1 - D("0.002"))
        loss = (D(100) - stop_fill) + (D(100) + stop_fill) * D("0.0015")
        assert sizing.stop_fill == stop_fill and sizing.loss_per_unit == loss
        assert sizing.reward_per_unit == D(10) - D(210) * D("0.0015")
        assert sizing.risk_budget == D(25)
        assert sizing.requested_quantity == D("4.560") == sizing.approved_quantity
        assert sizing.potential_loss == D("4.560") * loss <= D(25)
        assert sizing.estimated_costs == D("4.560") * (D(100) + stop_fill) * D("0.0015")
    assert all(item.passed and not item.binding for item in decision.limits)
    exposure = decision.exposure_after
    assert exposure is not None
    assert exposure.gross == D("456.000") and exposure.net == D("456.000")
    assert exposure.by_instrument == ((KEY, D("456.000")),)
    assert exposure.cash == D(10000) - D("456.000") * D("0.0015")
    assert decision.breaker_after.status == "armed"
    assert decision.policy_fingerprint == POLICY.fingerprint()


def test_reduce_when_instrument_limit_binds_against_equity_net_of_costs() -> None:
    decision = run(intent(stop="98", target="106"))
    assert decision.outcome == "reduce"
    assert decision.reason_codes == ("reduced:instrument_exposure",)
    assert decision.sizing is not None
    assert decision.sizing.requested_quantity == D("10.029")
    # 10.000 would exceed 10 % of the equity left after entry costs; 9.998 does not.
    assert decision.sizing.approved_quantity == D("9.998")
    with localcontext(CONTEXT):
        for quantity, inside in ((D("9.998"), True), (D("9.999"), False)):
            share = quantity * 100 / (D(10000) - quantity * 100 * D("0.0015"))
            assert (share <= D("0.10")) is inside
    exposure = decision.exposure_after
    assert exposure is not None
    with localcontext(CONTEXT):
        assert exposure.by_instrument[0][1] / exposure.equity <= D("0.10")


def test_value_exactly_on_the_limit_passes() -> None:
    free = RiskPolicy(fee_rate=D(0), slippage_rate=D(0), entry_gap_rate=D(0))
    decision = run(intent(stop="98", target="106"), policy=free)
    assert decision.reason_codes == ("reduced:instrument_exposure",)
    assert decision.approved_quantity == D("10.000")
    assert limit(decision, "instrument_exposure") == (D("0.10"), D("0.10"), True, True)


def test_limit_exhausted_by_existing_position_rejects() -> None:
    held = portfolio("10000", "10000", position(quantity="10", entry="100"))
    decision = run(book_state=held)
    assert decision.outcome == "reject"
    assert decision.reason_codes == ("limit_exhausted:instrument_exposure",)
    assert decision.approved_quantity == 0 and decision.exposure_after is None
    _, value, passed, binding = limit(decision, "instrument_exposure")
    assert not passed and binding and value > D("0.10")


def test_existing_position_same_direction_consumes_the_instrument_limit() -> None:
    held = portfolio("10000", "10000", position(quantity="7", entry="100"))
    decision = run(book_state=held)
    assert decision.outcome == "reduce"
    assert decision.reason_codes == ("reduced:instrument_exposure",)
    assert decision.approved_quantity == D("2.999")
    exposure = decision.exposure_after
    assert exposure is not None and exposure.by_instrument == ((KEY, D("999.900")),)


def test_conservative_rounding_to_tick_and_lot() -> None:
    long = run(intent(entry="100.004", stop="94.996", target="110.009"))
    assert long.sizing is not None
    assert (long.sizing.entry, long.sizing.stop, long.sizing.target) == (
        D("100.01"),
        D("94.99"),
        D("110.00"),
    )
    short = run(intent("short", entry="100.004", stop="105.001", target="90.009"))
    assert short.sizing is not None
    assert (short.sizing.entry, short.sizing.stop, short.sizing.target) == (
        D("100.00"),
        D("105.01"),
        D("90.01"),
    )
    for decision in (long, short):
        assert decision.approved_quantity % D("0.001") == 0


def test_stop_rounded_to_zero_is_rejected_not_divided() -> None:
    decision = run(
        intent(entry="0.5", stop="0.004", target="2"),
        market=snapshot(specs=(spec(tick_size=D("0.01")),), marks=(mark(price="0.5"),)),
    )
    assert decision.reason_codes == ("invalid_references",)


def test_reward_to_risk_net_of_costs_below_minimum_rejects() -> None:
    # Gross reward-to-risk 1.0 becomes lower once costs and the stop gap are counted.
    decision = run(intent(stop="95", target="105"))
    assert decision.outcome == "reject" and decision.reason_codes == ("reward_to_risk",)
    assert decision.sizing is not None and decision.sizing.reward_to_risk < 1


def test_below_instrument_minimum_rejects() -> None:
    market = snapshot(specs=(spec(min_quantity=D("5"), lot_size=D("1")),))
    decision = run(market=market)
    assert decision.reason_codes == ("below_minimum",)
    assert decision.approved_quantity == 0


def test_score_never_changes_admissibility_or_size() -> None:
    weak, strong = run(intent(score="0")), run(intent(score="100"))
    assert weak.intent_id != strong.intent_id
    assert (weak.outcome, weak.sizing, weak.limits, weak.exposure_after) == (
        strong.outcome,
        strong.sizing,
        strong.limits,
        strong.exposure_after,
    )


# --- direction, correlation and concentration ------------------------------------------


def test_short_requires_margin_settlement_and_policy() -> None:
    assert run(intent("short", stop="105", target="90")).outcome == "approve"
    spot = run(
        intent("short", stop="105", target="90", market="spot"),
        market=snapshot(SPOT, settlement="asset"),
    )
    assert spot.reason_codes == ("short_not_permitted",)
    closed = run(intent("short", stop="105", target="90"), policy=RiskPolicy(allow_short=False))
    assert closed.reason_codes == ("short_not_permitted",)


def test_spot_long_is_bounded_by_cash_including_costs() -> None:
    market = snapshot(SPOT, settlement="asset")
    wide = RiskPolicy(
        entry_gap_rate=D(0),
        risk_per_trade=D("0.1"),
        max_instrument_exposure=D("1"),
        max_market_exposure=D("1"),
        max_correlated_exposure=D("1"),
    )
    decision = run(
        intent(market="spot"), policy=wide, book_state=portfolio("300", "300"), market=market
    )
    # Cash with entry costs allows 2.995 units (exposure limits net of costs tie with it).
    assert "reduced:cash" in decision.reason_codes
    assert decision.approved_quantity == D("2.995")
    with localcontext(CONTEXT):
        assert decision.approved_quantity * D(100) * (1 + D("0.0015")) <= D(300)
    exposure = decision.exposure_after
    assert exposure is not None and exposure.cash >= 0


def test_opposite_open_position_is_rejected() -> None:
    held = portfolio("10000", "10000", position(quantity="-1", entry="100"))
    assert run(book_state=held).reason_codes == ("opposes_open_position",)


def _with_eth(**update: object) -> MarketSnapshot:
    return snapshot(KEY, ETH, **update)


def test_missing_correlation_assumed_one_counts_as_correlated() -> None:
    held = portfolio("10000", "10000", position(ETH, quantity="17", entry="100"))
    decision = run(intent(stop="98", target="106"), book_state=held, market=_with_eth())
    # 1700 already correlated by assumption; 20 % of equity net of costs leaves 2.999.
    assert decision.outcome == "reduce"
    assert "reduced:correlated_exposure" in decision.reason_codes
    assert decision.approved_quantity == D("2.999")


def test_missing_correlation_abstains_under_strict_policy() -> None:
    held = portfolio("10000", "10000", position(ETH, quantity="17", entry="100"))
    strict = RiskPolicy(missing_correlation="abstain")
    decision = run(policy=strict, book_state=held, market=_with_eth())
    assert decision.outcome == "abstain"
    assert decision.reason_codes == (f"correlation_missing:{ETH}",)


def _reading(value: str, at: datetime = T) -> CorrelationReading:
    return CorrelationReading(
        left=KEY, right=ETH, value=D(value), window_end=at, available_at=at, method="synthetic"
    )


def test_low_or_opposite_correlation_does_not_concentrate() -> None:
    held = portfolio("10000", "10000", position(ETH, quantity="17", entry="100"))
    low = run(book_state=held, market=_with_eth(correlations=(_reading("0.3"),)))
    assert low.outcome == "approve"
    hedge = run(book_state=held, market=_with_eth(correlations=(_reading("-0.9"),)))
    assert hedge.outcome == "approve"
    short_held = portfolio("10000", "10000", position(ETH, quantity="-17", entry="100"))
    inverse = run(
        intent(stop="98", target="106"),
        book_state=short_held,
        market=_with_eth(correlations=(_reading("-0.9"),)),
    )
    # A short in a negatively correlated asset moves with the long intent.
    assert "reduced:correlated_exposure" in inverse.reason_codes


def test_stale_correlation_is_treated_as_missing() -> None:
    held = portfolio("10000", "10000", position(ETH, quantity="17", entry="100"))
    old = _reading("0.1", T - timedelta(hours=2))
    decision = run(
        intent(stop="98", target="106"),
        book_state=held,
        market=_with_eth(correlations=(old,)),
    )
    assert "reduced:correlated_exposure" in decision.reason_codes


def test_leverage_and_market_limits() -> None:
    held = portfolio(
        "10000", "10000", position(ETH, quantity="45", entry="100"), position(quantity="0.5")
    )
    market = _with_eth(
        correlations=(
            _reading(
                "0",
            ),
        )
    )
    decision = run(book_state=held, market=market)
    # 4500 + 50 in the market, 50 % of equity net of costs: 4.496 of the 4.56 requested.
    assert decision.reason_codes == ("reduced:market_exposure",)
    assert decision.approved_quantity == D("4.496")
    levered = RiskPolicy(max_leverage=D("2"), max_market_exposure=D("1"))
    assert run(policy=levered, book_state=held, market=market).outcome == "approve"


# --- fail-closed inputs ----------------------------------------------------------------


@pytest.mark.parametrize(
    ("market", "reason"),
    [
        (snapshot(marks=()), f"mark_missing:{KEY}"),
        (snapshot(marks=(mark(at=T - timedelta(minutes=2)),)), f"mark_stale:{KEY}"),
        (snapshot(specs=()), f"instrument_unspecified:{KEY}"),
        (snapshot(volatilities=()), f"volatility_missing:{KEY}"),
        (snapshot(volatilities=(vol(horizon=STEP),)), f"volatility_missing:{KEY}"),
        (snapshot(books=()), f"book_missing:{KEY}"),
    ],
)
def test_missing_or_stale_inputs_abstain_and_count_failures(
    market: MarketSnapshot, reason: str
) -> None:
    decision = run(market=market)
    assert decision.outcome == "abstain" and decision.reason_codes == (reason,)
    assert not decision.limits and decision.sizing is None
    assert decision.breaker_after.consecutive_failures == 1


def test_input_from_the_future_is_not_visible() -> None:
    late = Mark.model_validate(_identity(KEY) | {"price": D(100), "available_at": T + STEP})
    decision = run(market=snapshot(marks=(late,)))
    assert decision.reason_codes == ("input_not_visible",)
    future_book = portfolio().model_copy(update={"as_of": T + STEP})
    assert run(book_state=future_book).reason_codes == ("input_not_visible",)


def test_book_optional_by_policy_and_fragile_book_rejected() -> None:
    open_book = RiskPolicy(require_book=False)
    decision = run(policy=open_book, market=snapshot(books=()))
    assert decision.outcome == "approve"
    assert "book_depth" not in {item.name for item in decision.limits}
    wide = run(market=snapshot(books=(book(spread="0.002"),)))
    assert wide.reason_codes == ("book_fragile:spread",)
    empty = run(market=snapshot(books=(book(depth="0"),)))
    assert empty.reason_codes == ("book_fragile:depth",)
    thin = run(market=snapshot(books=(book(depth="3000"),)))
    assert thin.reason_codes == ("reduced:book_depth",)
    assert thin.approved_quantity == D("3.000")


def test_volatility_above_limit_rejects() -> None:
    assert run(market=snapshot(volatilities=(vol(value="0.06"),))).reason_codes == (
        "volatility_limit",
    )


def test_intent_status_validity_conflict_and_fusion() -> None:
    assert run(intent(status="no_signal")).reason_codes == ("intent_not_signal",)
    expired = run(intent(valid=STEP), as_of=T + STEP)
    assert expired.reason_codes == ("intent_expired",)
    assert expired.breaker_after.consecutive_failures == 0
    fusion = FusionRef(
        asset="BTC",
        as_of=T,
        status="abstained",
        direction_index=None,
        abstention=("single_observation_population",),
        fingerprint="0" * 64,
    )
    assert run(intent(fusion=fusion)).reason_codes == ("fusion_blocked",)


def test_strategy_conflict_rejects_and_mismatched_resolution_raises() -> None:
    long, short = intent(), intent("short", stop="105", target="90")
    registry = default_registry()
    # A synthetic strategy is not registered; build resolutions through the policy.
    with pytest.raises(KeyError):
        resolve(registry, [long, short])
    conflict = _resolution(long, "conflict")
    assert run(long, resolution=conflict).reason_codes == ("strategy_conflict",)
    other = _resolution(short, "selected")
    with pytest.raises(ValueError, match="resolution selected"):
        run(long, resolution=other)


def _resolution(decision: StrategyDecision, status: str) -> object:
    from quantcore.strategy.conflicts import Resolution

    selected = decision.decision_id if status == "selected" else None
    return Resolution(
        policy=ConflictPolicy(),
        instrument=decision.instrument,
        market=decision.market,
        as_of=decision.as_of,
        status=status,  # type: ignore[arg-type]
        direction=decision.direction if selected else None,
        selected=selected,
        strategy="synthetic-intent@1" if selected else None,
        considered=(decision.decision_id,),
        reason="consensus" if selected else "opposing_directions",
    )


# --- drawdown, breaker, failure and restart --------------------------------------------


def test_drawdown_at_exact_limit_trips_and_just_below_admits() -> None:
    at_limit = run(book_state=portfolio("9000", "10000"))
    assert at_limit.reason_codes == ("drawdown_limit",)
    assert at_limit.breaker_after.status == "tripped"
    assert at_limit.breaker_after.reasons == ("drawdown_limit",)
    below = run(book_state=portfolio("9000.01", "10000"))
    assert below.outcome == "approve"


def test_nonpositive_equity_trips() -> None:
    decision = run(book_state=portfolio("0", "10000"))
    assert decision.reason_codes == ("equity_nonpositive",)
    assert decision.breaker_after.status == "tripped"


def test_tripped_breaker_rejects_even_strong_signal_until_explicit_reset() -> None:
    tripped = run(book_state=portfolio("8000", "10000")).breaker_after
    strong = run(intent(score="100"), state=tripped)
    assert strong.reason_codes == ("breaker_tripped",)
    with pytest.raises(ValueError, match="reset refused"):
        breaker.reset(tripped, POLICY, T, "operator", D("0.08"))
    with pytest.raises(ValueError, match="operator reason"):
        breaker.reset(tripped, POLICY, T, " ", D("0"))
    recovering = breaker.reset(tripped, POLICY, T, "reviewed", D("0.01"))
    assert recovering.status == "recovering" and recovering.recovery_remaining == 5
    decision = run(state=recovering)
    assert decision.outcome == "reduce"
    assert decision.reason_codes == ("reduced:breaker_recovering",)
    assert decision.approved_quantity == D("2.280")
    state = decision.breaker_after
    for _ in range(4):
        state = run(state=state).breaker_after
    assert state.status == "armed"
    assert [(t.source, t.target) for t in state.transitions] == [
        ("armed", "tripped"),
        ("tripped", "recovering"),
        ("recovering", "armed"),
    ]


def test_consecutive_failures_trip_and_success_clears_count() -> None:
    state = initial(T - HORIZON)
    stale = snapshot(marks=())
    first = run(market=stale, state=state).breaker_after
    cleared = run(state=first).breaker_after
    assert first.consecutive_failures == 1 and cleared.consecutive_failures == 0
    for _ in range(3):
        state = run(market=stale, state=state).breaker_after
    assert state.status == "tripped"
    assert state.reasons == (f"consecutive_failures:mark_missing:{KEY}",)
    assert run(state=state).reason_codes == ("breaker_tripped",)


def test_trip_during_recovery_trips_again() -> None:
    tripped = breaker.trip(initial(T - HORIZON), T - HORIZON, "manual")
    recovering = breaker.reset(tripped, POLICY, T - HORIZON, "reviewed", D(0))
    again = run(book_state=portfolio("8000", "10000"), state=recovering).breaker_after
    assert again.status == "tripped" and again.recovery_remaining == 0


def test_breaker_state_invariants() -> None:
    with pytest.raises(ValidationError):
        BreakerState(status="tripped", since=T)
    with pytest.raises(ValidationError):
        BreakerState(status="recovering", since=T)
    with pytest.raises(ValueError, match="only a tripped"):
        breaker.reset(initial(T), POLICY, T, "op", D(0))
    with pytest.raises(ValueError, match="back in time"):
        breaker.trip(initial(T), T - STEP, "x")


def test_restart_from_persisted_state_reproduces_decisions() -> None:
    request = RiskRequest(
        as_of=T,
        policy=POLICY,
        portfolio=portfolio("10000", "10000", position(ETH, quantity="3")),
        market=_with_eth(correlations=(_reading("0.8"),)),
        breaker=breaker.reset(
            breaker.trip(initial(T - HORIZON), T - HORIZON, "manual"),
            POLICY,
            T - HORIZON,
            "reviewed",
            D(0),
        ),
        intent=intent(),
    )
    first = evaluate(request)
    restored = RiskRequest.model_validate_json(request.model_dump_json())
    second = evaluate(restored)
    assert first == second and first.decision_id == second.decision_id
    persisted = BreakerState.model_validate_json(first.breaker_after.model_dump_json())
    assert persisted == first.breaker_after


# --- contracts -------------------------------------------------------------------------


def test_contracts_reject_floats_negative_sizes_and_invalid_policy() -> None:
    with pytest.raises(ValidationError):
        Mark.model_validate(_identity(KEY) | {"price": 100.0})
    with pytest.raises(ValidationError):
        Mark.model_validate(_identity(KEY) | {"price": D("-1")})
    with pytest.raises(ValidationError):
        position(quantity="0")
    with pytest.raises(ValidationError):
        spec(lot_size=D("0"))
    with pytest.raises(ValidationError):
        spec(min_quantity=D("0.0015"))
    with pytest.raises(ValidationError):
        RiskPolicy(risk_per_trade=D("0"))
    with pytest.raises(ValidationError):
        RiskPolicy(reset_drawdown=D("0.2"))
    with pytest.raises(ValidationError):
        RiskPolicy(max_instrument_exposure=D("0.6"))
    with pytest.raises(ValidationError):
        RiskPolicy(fee_rate=True)  # type: ignore[arg-type]
    with pytest.raises(ValidationError):
        _reading("1.5")
    with pytest.raises(ValidationError):
        portfolio("1", "1", position(), position())
    with pytest.raises(ValidationError):
        snapshot(marks=(mark(), mark()))


def test_decision_vocabulary_is_closed_and_consistent() -> None:
    decision = run()
    data = decision.model_dump()
    with pytest.raises(ValidationError):
        RiskDecision.model_validate(data | {"reason_codes": ("reduced:other",)})
    with pytest.raises(ValidationError):
        RiskDecision.model_validate(data | {"outcome": "reject"})
    with pytest.raises(ValidationError):
        RiskDecision.model_validate(data | {"outcome": "reduce", "reason_codes": ("reduced:cash",)})
    assert {reason_base(c) for c in decision.reason_codes} <= APPROVE_REASONS
    assert "breaker_tripped" in REJECT_REASONS and "mark_stale" in ABSTAIN_REASONS


def test_replay_is_deterministic() -> None:
    assert run().decision_id == run().decision_id
    assert run().decision_id != run(policy=RiskPolicy(fee_rate=D("0.002"))).decision_id


# --- F4 integration: strategy intent, risk admissibility --------------------------------


def _uptrend() -> tuple[IndicatorBar, ...]:
    result = []
    for index in range(60):
        close = D(100 + index)
        end = T - 60 * STEP + (index + 1) * STEP
        result.append(
            IndicatorBar(
                open_at=end - STEP,
                end_at=end,
                available_at=end,
                open=close - 1,
                high=close + D("0.5"),
                low=close - D("1.5"),
                close=close,
                base_volume=D(1),
                reference=f"u-{index}",
            )
        )
    return tuple(result)


def test_strategy_intent_then_risk_admissibility_without_orders() -> None:
    path = _uptrend()
    context = StrategyContext(SERIES, STEP, T, path, standard_evidence(path, SERIES, STEP, T))
    registry = default_registry()
    decisions = registry.evaluate(context)
    resolution = resolve(registry, decisions)
    assert resolution.status == "selected"
    chosen = next(d for d in decisions if d.decision_id == resolution.selected)
    market = snapshot(
        marks=(mark(price=str(path[-1].close)),),
        volatilities=(vol(horizon=chosen.horizon),),
    )
    decision = run(chosen, market=market, resolution=resolution)
    assert decision.outcome in ("approve", "reduce", "reject")
    assert decision.intent_id == chosen.decision_id
    assert all(item.passed for item in decision.limits) or decision.outcome == "reject"
    assert "no order is created" in decision.notes[0]
    # Without the volatility over the intent horizon the engine fails closed.
    assert run(chosen, resolution=resolution).outcome == "abstain"
    assert TrendFollowing().definition.name in {d.strategy for d in decisions}


# --- findings of the independent review (B1-B6, N1-N7) ---------------------------------


def test_entry_far_from_mark_is_rejected_and_exposure_uses_the_worse_price() -> None:
    far = run(intent(entry="50", stop="40", target="150"))
    assert far.reason_codes == ("entry_far_from_mark",)
    short = run(intent("short", entry="99.6", stop="105", target="90"))
    assert short.sizing is not None and short.sizing.entry == D("99.6")
    # The short is sized from the reference entry but measured at the higher mark.
    assert short.sizing.notional == short.approved_quantity * 100
    long = run(intent(entry="99.6", stop="95", target="110"))
    assert long.sizing is not None and long.sizing.entry == D("100")


@pytest.mark.parametrize(
    ("price", "direction"), [("94", "long"), ("111", "long"), ("106", "short")]
)
def test_intent_already_invalidated_by_the_mark_is_rejected(price: str, direction: str) -> None:
    decision = (
        intent() if direction == "long" else intent("short", entry="100", stop="105", target="90")
    )
    market = snapshot(marks=(mark(price=price),))
    policy = RiskPolicy(max_entry_deviation=D("0.2"))
    assert run(decision, policy=policy, market=market).reason_codes == ("invalidated_by_mark",)


def test_old_observation_published_now_is_stale() -> None:
    old = Mark.model_validate(
        _identity(KEY) | {"price": D(100), "observed_at": T - timedelta(hours=2)}
    )
    assert run(market=snapshot(marks=(old,))).reason_codes == (f"mark_stale:{KEY}",)
    late_window = CorrelationReading(
        left=KEY,
        right=ETH,
        value=D("0.1"),
        window_end=T - timedelta(hours=2),
        available_at=T,
        method="synthetic",
    )
    held = portfolio("10000", "10000", position(ETH, quantity="17"))
    decision = run(
        intent(stop="98", target="106"),
        book_state=held,
        market=_with_eth(correlations=(late_window,)),
    )
    assert "reduced:correlated_exposure" in decision.reason_codes


def test_reset_drawdown_comes_from_the_book_not_the_caller() -> None:
    from quantcore.risk.engine import current_drawdown, reset_breaker

    tripped = breaker.trip(initial(T - HORIZON), T - HORIZON, "drawdown_limit")
    for value in (0.0, D("-5"), D("NaN"), True):
        with pytest.raises(ValueError, match="exact Decimal"):
            breaker.reset(tripped, POLICY, T, "op", value)  # type: ignore[arg-type]
    deep = portfolio("8000", "10000")
    assert current_drawdown(POLICY, deep, snapshot(), T) == D("0.2")
    with pytest.raises(ValueError, match="reset refused"):
        reset_breaker(tripped, POLICY, T, "op", deep, snapshot())
    with pytest.raises(ValueError, match="mark"):
        reset_breaker(
            tripped, POLICY, T, "op", portfolio("10000", "10000", position()), snapshot(marks=())
        )
    recovered = reset_breaker(tripped, POLICY, T, "op", portfolio("9800", "10000"), snapshot())
    assert recovered.status == "recovering"


def test_rejections_before_market_inputs_do_not_clear_failures() -> None:
    state = run(market=snapshot(marks=())).breaker_after
    fusion = FusionRef(
        asset="BTC",
        as_of=T,
        status="abstained",
        direction_index=None,
        abstention=("x",),
        fingerprint="0" * 64,
    )
    for _ in range(3):
        state = run(intent(fusion=fusion), state=state).breaker_after
        assert state.consecutive_failures == 1
    state = run(market=snapshot(marks=()), state=state).breaker_after
    state = run(market=snapshot(marks=()), state=state).breaker_after
    assert state.status == "tripped"


def test_post_decision_leverage_stays_within_limit_after_costs() -> None:
    full = RiskPolicy(
        risk_per_trade=D("1"),
        max_instrument_exposure=D("1"),
        max_market_exposure=D("1"),
        max_correlated_exposure=D("1"),
        max_leverage=D("1"),
    )
    decision = run(policy=full)
    exposure = decision.exposure_after
    assert decision.outcome == "reduce" and exposure is not None
    assert exposure.leverage <= full.max_leverage
    assert all(item.value <= item.limit for item in decision.limits)


def test_missing_correlation_counts_an_opposite_position_too() -> None:
    held = portfolio("10000", "10000", position(ETH, quantity="-30"))
    decision = run(book_state=held, market=_with_eth())
    assert decision.reason_codes == ("limit_exhausted:correlated_exposure",)


def test_stale_portfolio_state_abstains() -> None:
    old = portfolio().model_copy(update={"as_of": T - timedelta(days=30)})
    decision = run(book_state=old)
    assert decision.reason_codes == ("state_stale",)
    assert decision.breaker_after.consecutive_failures == 1


def test_floored_quotient_never_crosses_the_cash_limit() -> None:
    wide = RiskPolicy(
        risk_per_trade=D("0.1"),
        max_instrument_exposure=D("1"),
        max_market_exposure=D("1"),
        max_correlated_exposure=D("1"),
        fee_rate=D(0),
        slippage_rate=D(0),
    )
    cash = "299." + "9" * 60
    decision = run(
        intent(market="spot"),
        policy=wide,
        book_state=portfolio(cash, cash),
        market=snapshot(SPOT, settlement="asset"),
    )
    assert decision.approved_quantity * 100 <= D(cash)
    assert all(item.value <= item.limit for item in decision.limits)


def test_decision_rejects_incoherent_admissions() -> None:
    reduced = run(intent(stop="98", target="106"))
    data = reduced.model_dump()
    with pytest.raises(ValidationError):
        RiskDecision.model_validate(data | {"limits": ()})
    with pytest.raises(ValidationError):
        RiskDecision.model_validate(data | {"reason_codes": ("reduced:cash",)})
    approved = run().model_dump()
    with pytest.raises(ValidationError):
        RiskDecision.model_validate(approved | {"reason_codes": ("within_limits:foo",)})
    sizing = approved["sizing"] | {"potential_loss": D(1)}
    with pytest.raises(ValidationError):
        RiskDecision.model_validate(approved | {"sizing": sizing})


def test_breaker_history_must_be_a_valid_chain() -> None:
    from quantcore.risk.breaker import Transition

    skipped = (
        Transition(at=T, source="armed", target="tripped", reason="x"),
        Transition(at=T, source="tripped", target="armed", reason="x"),
    )
    with pytest.raises(ValidationError):
        BreakerState(status="armed", since=T, transitions=skipped)
    sneaky = (
        Transition(at=T, source="armed", target="tripped", reason="x"),
        Transition(at=T, source="tripped", target="recovering", reason="manual"),
    )
    with pytest.raises(ValidationError):
        BreakerState(status="recovering", since=T, recovery_remaining=1, transitions=sneaky)


def test_fingerprints_ignore_listing_order() -> None:
    a = portfolio("1", "1", position(), position(ETH))
    b = portfolio("1", "1", position(ETH), position())
    assert a.fingerprint() == b.fingerprint()
    assert snapshot(KEY, ETH).fingerprint() == snapshot(ETH, KEY).fingerprint()


def test_entry_gap_margin_sizes_against_the_worst_entry_and_caps_the_fill() -> None:
    gapped = RiskPolicy(entry_gap_rate=D("0.01"))
    for direction, stop, target, worst in (
        ("long", "95", "110", D("101.00")),
        ("short", "105", "90", D("99.00")),
    ):
        decision = run(intent(direction, stop=stop, target=target), policy=gapped)
        base = run(intent(direction, stop=stop, target=target))
        assert decision.sizing is not None and base.sizing is not None
        assert decision.sizing.entry == D(100) and decision.sizing.max_entry_price == worst
        assert base.sizing.max_entry_price == D(100)
        assert decision.sizing.loss_per_unit > base.sizing.loss_per_unit
        assert decision.sizing.approved_quantity < base.sizing.approved_quantity
        with localcontext(CONTEXT):
            stop_fill = decision.sizing.stop_fill
            at_worst = abs(worst - stop_fill) + (worst + stop_fill) * D("0.0015")
        assert decision.sizing.loss_per_unit == at_worst


def test_entry_gap_rate_is_part_of_the_policy_fingerprint() -> None:
    assert RiskPolicy().entry_gap_rate == D("0.01")
    assert RiskPolicy(entry_gap_rate=D(0)).fingerprint() != RiskPolicy().fingerprint()
    with pytest.raises(ValueError):
        RiskPolicy(entry_gap_rate=D("-0.01"))
