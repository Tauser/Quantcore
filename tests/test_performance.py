"""Synthetic controlled cases for the F5.3 Performance Engine (manual, independent checks)."""

import math
import statistics
from datetime import UTC, datetime, timedelta
from decimal import Decimal as D

import pytest
from hypothesis import given, settings
from hypothesis import strategies as st
from pydantic import ValidationError
from test_execution import ASSET, T, asset_spec

from quantcore.execution.ledger import Ledger
from quantcore.execution.links import aligned_risk_policy, risk_cost_gap
from quantcore.execution.model import ExecutionModel
from quantcore.execution.orders import Fill
from quantcore.performance import benchmark as bench
from quantcore.performance.bootstrap import bootstrap_interval, default_block_length
from quantcore.performance.contracts import (
    BarExtreme,
    EquityPoint,
    FundingFlow,
    Metric,
    PerformanceSpec,
)
from quantcore.performance.experiment import (
    ExperimentError,
    ExperimentInputs,
    ExperimentManifest,
    compare_reports,
    reproduces,
    run_experiment,
)
from quantcore.performance.metrics import (
    Drawdown,
    SeriesError,
    activity_metrics,
    budget_metrics,
    equity_metrics,
    gross_equity_points,
    period_returns,
    sharpe_ratio,
    sortino_ratio,
    trade_metrics,
)
from quantcore.performance.trades import TradeError, build_trades
from quantcore.risk.contracts import RiskPolicy

pytestmark = pytest.mark.synthetic

HOUR = timedelta(hours=1)
SPEC = PerformanceSpec(period=HOUR, min_returns=3, min_trades=3, resamples=200, seed=7)


def curve(values: list[str], gross: str = "0", step: timedelta = HOUR) -> tuple[EquityPoint, ...]:
    return tuple(
        EquityPoint(as_of=T + step * i, equity=D(v), gross=D(gross)) for i, v in enumerate(values)
    )


def get(metrics: tuple[Metric, ...], name: str) -> Metric:
    return next(m for m in metrics if m.name == name)


def fill(
    name: str,
    side: str,
    quantity: str,
    price: str,
    minute: int,
    *,
    ref: str | None = None,
    fee: str = "0",
    key: str = "BTCUSDT",
) -> Fill:
    return Fill(
        fill_id=name,
        order_id=name,
        venue="synthetic",
        market="spot",
        instrument=key,
        side=side,  # type: ignore[arg-type]
        quantity=D(quantity),
        price=D(price),
        reference_price=D(price if ref is None else ref),
        liquidity="taker",
        fee=D(fee),
        filled_at=T + timedelta(minutes=minute),
        known_at=T + timedelta(minutes=minute, seconds=1),
        bar_open_at=T + timedelta(minutes=minute - 1),
        model_fingerprint="0" * 64,
    )


KEY = "synthetic|spot|BTCUSDT"


# ----------------------------------------------------------------------- trades


def test_long_round_trip_adds_up_exactly() -> None:
    fills = [
        fill("a", "buy", "2", "100.1", 5, ref="100", fee="0.2"),
        fill("b", "sell", "2", "109.9", 25, ref="110", fee="0.2"),
    ]
    book = build_trades(fills)
    (trade,) = book.trades
    assert (trade.side, trade.quantity, trade.entry_price, trade.exit_price) == (
        "long",
        D(2),
        D("100.1"),
        D("109.9"),
    )
    assert trade.gross_pnl == D(20)
    assert trade.slippage == D("0.4")
    assert trade.fees == D("0.4")
    assert trade.net_pnl == D("19.2") == trade.gross_pnl - trade.slippage - trade.fees
    assert abs(trade.net_return - D("19.2") / D("200.2")) < D("1e-25")
    assert book.open_positions == ()


def test_short_round_trip_and_slippage_sign() -> None:
    fills = [
        fill("a", "sell", "1", "99.5", 5, ref="100", fee="0.1"),
        fill("b", "buy", "1", "90.5", 25, ref="90", fee="0.1"),
    ]
    (trade,) = build_trades(fills).trades
    assert trade.side == "short"
    assert trade.gross_pnl == D(10)
    assert trade.slippage == D(1)  # 0.5 below the reference when selling, 0.5 above when buying
    assert trade.net_pnl == D(10) - D(1) - D("0.2") == D("8.8")


def test_better_than_reference_is_negative_slippage() -> None:
    fills = [
        fill("a", "buy", "1", "99", 5, ref="100"),
        fill("b", "sell", "1", "111", 25, ref="110"),
    ]
    (trade,) = build_trades(fills).trades
    assert trade.slippage == D(-2)
    assert trade.net_pnl == trade.gross_pnl - trade.slippage == D(12)


def test_scaling_in_and_partial_exits_use_average_cost() -> None:
    fills = [
        fill("a", "buy", "1", "100", 5),
        fill("b", "buy", "3", "104", 10),
        fill("c", "sell", "1", "110", 15),
        fill("d", "sell", "3", "102", 20),
    ]
    (trade,) = build_trades(fills).trades
    assert trade.entry_price == D(103)
    assert trade.quantity == D(4)
    assert trade.net_pnl == (D(110) - D(103)) + 3 * (D(102) - D(103)) == D(4)
    assert trade.fills == 4


def test_reversal_splits_fill_fee_and_slippage() -> None:
    fills = [
        fill("a", "buy", "1", "100", 5),
        fill("b", "sell", "3", "110", 25, ref="111", fee="0.3"),
        fill("c", "buy", "2", "100", 45),
    ]
    book = build_trades(fills)
    first, second = book.trades
    assert (first.side, first.quantity, first.fees, first.slippage) == (
        "long",
        D(1),
        D("0.1"),
        D(1),
    )
    assert first.net_pnl == D(10) - D("0.1")
    assert (second.side, second.quantity, second.fees, second.slippage) == (
        "short",
        D(2),
        D("0.2"),
        D(2),
    )
    assert second.net_pnl == D(20) - D("0.2")
    assert first.trade_id == f"{KEY}#1" and second.trade_id == f"{KEY}#2"
    assert book.open_positions == ()


def test_open_position_is_not_a_closed_trade_and_funding_is_assigned() -> None:
    fills = [
        fill("a", "buy", "1", "100", 5),
        fill("b", "sell", "1", "101", 125),
        fill("c", "buy", "1", "100", 200),
    ]
    flows = [
        FundingFlow(key=KEY, at=T + timedelta(minutes=60), amount=D("-0.5")),
        FundingFlow(key=KEY, at=T + timedelta(minutes=300), amount=D("-0.7")),
    ]
    book = build_trades(fills, funding=flows)
    (trade,) = book.trades
    assert trade.funding == D("-0.5") and trade.net_pnl == D("0.5")
    assert book.open_positions == (KEY,)
    assert book.unassigned_funding == D("-0.7")


def test_excursions_use_bars_after_the_entry_bar_through_the_exit_bar() -> None:
    fills = [fill("a", "buy", "1", "100", 10), fill("b", "sell", "1", "104", 40)]

    def bar(minute: int, high: str, low: str) -> BarExtreme:
        return BarExtreme(
            open_at=T + timedelta(minutes=minute),
            end_at=T + timedelta(minutes=minute + 5),
            high=D(high),
            low=D(low),
        )

    bars = {
        KEY: (
            bar(9, "150", "50"),  # the entry bar: excluded
            bar(15, "108", "97"),
            bar(39, "106", "101"),  # the exit bar: included
            bar(60, "200", "10"),  # after the exit: excluded
        )
    }
    (trade,) = build_trades(fills, bars=bars).trades
    assert trade.mfe == D("0.08") and trade.mae == D("0.03") and trade.bars == 2


def test_fills_at_the_same_instant_keep_the_ledger_order() -> None:
    # entry and protective stop can fill in the same bar; hashed ids must not reorder them
    fills = [fill("z-entry", "buy", "1", "100", 5), fill("a-stop", "sell", "1", "99", 5)]
    (trade,) = build_trades(fills).trades
    assert trade.side == "long" and trade.net_pnl == D(-1)


def test_duplicate_fill_ids_are_refused() -> None:
    with pytest.raises(TradeError):
        build_trades([fill("a", "buy", "1", "100", 5), fill("a", "sell", "1", "101", 6)])


def test_trades_match_the_ledger_realized_pnl_net_of_fees() -> None:
    model = ExecutionModel()
    ledger = Ledger(D(10000), "USDT", (asset_spec(),), model)
    fills = [
        Fill(
            fill_id=name,
            order_id=name,
            venue="synthetic",
            market="spot",
            instrument="BTCUSDT",
            side=side,  # type: ignore[arg-type]
            quantity=D(q),
            price=D(price),
            reference_price=D(price) - D("0.5"),
            liquidity="taker",
            fee=D(q) * D(price) * D("0.001"),
            filled_at=T + timedelta(minutes=m),
            known_at=T + timedelta(minutes=m, seconds=1),
            bar_open_at=T + timedelta(minutes=m - 1),
            model_fingerprint="0" * 64,
        )
        for name, side, q, price, m in (
            ("a", "buy", "1.5", "100", 5),
            ("b", "buy", "0.5", "101.5", 10),
            ("c", "sell", "1", "104", 15),
            ("d", "sell", "1", "99", 20),
        )
    ]
    for item in fills:
        ledger.apply_fill(item)
    assert ASSET.endswith("BTCUSDT")
    (trade,) = build_trades(fills).trades
    assert abs(trade.net_pnl - (ledger.realized - ledger.fees)) < D("1e-9")


# ---------------------------------------------------------------------- metrics


def test_manual_curve_return_drawdown_and_ratios_match_independent_math() -> None:
    points = curve(["100", "110", "99", "108.9"])
    returns = period_returns(points, SPEC)
    assert returns == (D("0.1"), D("-0.1"), D("0.1"))
    metrics = equity_metrics(points, SPEC)
    floats = [0.1, -0.1, 0.1]
    expected = statistics.mean(floats) / statistics.stdev(floats)
    assert float(get(metrics, "sharpe").value) == pytest.approx(expected)  # type: ignore[arg-type]
    downside = math.sqrt(sum(min(r, 0) ** 2 for r in floats) / 3)
    assert float(get(metrics, "sortino").value) == pytest.approx(  # type: ignore[arg-type]
        statistics.mean(floats) / downside
    )
    assert get(metrics, "net_return").value == D("0.089")
    assert get(metrics, "max_drawdown").value == D("0.1")
    assert get(metrics, "max_drawdown_duration").value == D(2)  # peak at 1, never recovered
    assert get(metrics, "current_drawdown").value == D("0.01")
    assert get(metrics, "return_over_drawdown").value == D("0.89")


def test_drawdown_episodes_duration_and_recovery() -> None:
    points = curve(["100", "90", "100", "120", "60", "70", "120", "119"])
    drawdown = Drawdown(points, SPEC)
    assert drawdown.max_depth == D("0.5")
    assert drawdown.max_duration == 3  # peak at index 3, recovered at index 6
    assert drawdown.max_recovered is True
    assert drawdown.longest == 3
    assert abs(drawdown.current - (D(1) - D(119) / D(120))) < D("1e-25")


def test_constant_curve_has_undefined_ratios_not_zeros() -> None:
    metrics = equity_metrics(curve(["100"] * 6), SPEC)
    assert get(metrics, "net_return").value == 0
    for name in ("sharpe", "sortino", "calmar", "return_over_drawdown"):
        assert get(metrics, name).value is None
    assert get(metrics, "sharpe").undefined_reason == "zero_volatility"
    assert get(metrics, "calmar").undefined_reason == "no_drawdown"
    assert get(metrics, "max_drawdown").value == 0
    assert sharpe_ratio([D("0.01")] * 10, SPEC) is None  # constant non-zero return
    assert sortino_ratio([D("0.01")] * 10, SPEC) is None


def test_annualized_figures_need_the_declared_window() -> None:
    short = equity_metrics(curve(["100", "101", "100", "102", "103"]), SPEC)
    assert get(short, "annualized_return").value is None
    assert "shorter" in (get(short, "annualized_sharpe").undefined_reason or "")
    assert get(short, "sharpe").value is not None
    daily = PerformanceSpec(period=timedelta(days=1), min_returns=3, resamples=200)
    values = ["100"]
    for i in range(40):
        values.append(str(D(values[-1]) * (D("1.01") if i % 2 == 0 else D("0.995"))))
    points = curve(values, step=timedelta(days=1))
    metrics = equity_metrics(points, daily)
    returns = period_returns(points, daily)
    sharpe = float(get(metrics, "sharpe").value)  # type: ignore[arg-type]
    assert float(get(metrics, "annualized_sharpe").value) == pytest.approx(  # type: ignore[arg-type]
        sharpe * math.sqrt(365)
    )
    total = float(points[-1].equity / points[0].equity) - 1
    annual = (1 + total) ** (365 / len(returns)) - 1
    assert float(get(metrics, "annualized_return").value) == pytest.approx(annual)  # type: ignore[arg-type]
    assert float(get(metrics, "calmar").value) == pytest.approx(  # type: ignore[arg-type]
        annual / float(get(metrics, "max_drawdown").value)  # type: ignore[arg-type]
    )


def test_risk_free_rate_enters_the_excess_return() -> None:
    daily = PerformanceSpec(period=timedelta(days=1), risk_free_annual=D("0.0365"))
    returns = [D("0.011"), D("-0.009"), D("0.021")]
    rate = 0.0365 / 365
    floats = [float(r) - rate for r in returns]
    assert float(sharpe_ratio(returns, daily)) == pytest.approx(  # type: ignore[arg-type]
        statistics.mean(floats) / statistics.stdev(floats)
    )


def test_irregular_or_short_series_are_refused() -> None:
    with pytest.raises(SeriesError):
        period_returns(curve(["100"]), SPEC)
    gap = (*curve(["100", "101"]), EquityPoint(as_of=T + HOUR * 5, equity=D(102), gross=D(0)))
    with pytest.raises(SeriesError):
        period_returns(gap, SPEC)
    with pytest.raises(ValidationError):
        EquityPoint(as_of=T, equity=D(0), gross=D(0))


def test_exposure_and_turnover() -> None:
    points = (
        EquityPoint(as_of=T, equity=D(100), gross=D(0)),
        EquityPoint(as_of=T + HOUR, equity=D(100), gross=D(50)),
        EquityPoint(as_of=T + 2 * HOUR, equity=D(100), gross=D(100)),
        EquityPoint(as_of=T + 3 * HOUR, equity=D(100), gross=D(0)),
    )
    metrics = equity_metrics(points, SPEC)
    assert get(metrics, "time_in_market").value == D("0.5")
    assert get(metrics, "mean_gross_exposure").value == D("0.375")
    assert get(metrics, "max_gross_exposure").value == D(1)
    fills = (fill("a", "buy", "1", "50", 30), fill("b", "sell", "1", "50", 90))
    activity = activity_metrics(points, fills, SPEC)
    assert get(activity, "traded_notional").value == D(100)
    assert get(activity, "turnover").value == D(1)
    assert get(activity, "maker_share").value == 0


def _trades_from_pnls(pnls: list[str]) -> list:
    fills = []
    for i, pnl in enumerate(pnls):
        base = i * 100
        exit_price = D(100) + D(pnl)
        fills.append(fill(f"o{i}", "buy", "1", "100", base + 5))
        fills.append(fill(f"c{i}", "sell", "1", str(exit_price), base + 55))
    return list(build_trades(fills).trades)


def test_trade_metrics_manual_example() -> None:
    trades = _trades_from_pnls(["10", "-5", "20", "-10", "-5"])
    metrics = trade_metrics(trades, SPEC)
    assert get(metrics, "closed_trades").value == 5
    assert get(metrics, "hit_rate").value == D("0.4")
    assert get(metrics, "profit_factor").value == D("1.5")  # 30 / 20
    assert get(metrics, "expectancy").value == D(2)
    assert get(metrics, "expectancy_return").value == D("0.02")
    assert get(metrics, "average_win").value == D(15)
    assert abs(get(metrics, "average_loss").value - D(20) / D(3)) < D("1e-25")  # type: ignore[operator]
    assert abs(get(metrics, "payoff_ratio").value - D("2.25")) < D("1e-25")  # type: ignore[operator]
    assert get(metrics, "largest_loss").value == D(10)
    assert get(metrics, "max_consecutive_losses").value == 2
    assert get(metrics, "net_pnl").value == D(10)
    assert get(metrics, "closed_trades").reliability == "ok"


def test_zero_trades_all_wins_all_losses() -> None:
    none = trade_metrics([], SPEC)
    for name in ("hit_rate", "profit_factor", "expectancy", "payoff_ratio"):
        assert get(none, name).value is None
        assert get(none, name).undefined_reason == "no_closed_trades"
    wins = trade_metrics(_trades_from_pnls(["1", "2", "3"]), SPEC)
    assert get(wins, "hit_rate").value == 1
    assert get(wins, "profit_factor").value is None
    assert get(wins, "profit_factor").undefined_reason == "no_losing_trades"
    assert get(wins, "average_loss").value is None
    losses = trade_metrics(_trades_from_pnls(["-1", "-2", "-3"]), SPEC)
    assert get(losses, "hit_rate").value == 0
    assert get(losses, "profit_factor").value == 0
    assert get(losses, "max_consecutive_losses").value == 3
    flat = trade_metrics(_trades_from_pnls(["0", "0"]), SPEC)
    assert get(flat, "hit_rate").value == 0
    assert get(flat, "profit_factor").undefined_reason == "no_profit_and_no_loss"
    assert get(trade_metrics(_trades_from_pnls(["1"]), SPEC), "hit_rate").reliability == (
        "small_sample"
    )


def test_gross_curve_adds_back_fees_and_slippage_known_by_each_sample() -> None:
    fills = (
        fill("a", "buy", "1", "100.5", 30, ref="100", fee="0.2"),
        fill("b", "sell", "1", "109.5", 150, ref="110", fee="0.3"),
    )
    points = curve(["1000", "999.3", "1008.0", "1008.0"])
    gross = gross_equity_points(points, fills)
    assert [p.equity for p in gross] == [D(1000), D("1000.0"), D("1008.7"), D("1009.5")]
    assert gross[3].equity - points[3].equity == D("0.5") + D("0.2") + D("0.5") + D("0.3")
    metrics = equity_metrics(points, SPEC, gross_points=gross)
    assert (
        get(metrics, "cost_drag").value
        == get(metrics, "gross_return").value - get(metrics, "net_return").value
    )  # type: ignore[operator]


# -------------------------------------------------------------------- bootstrap


def test_bootstrap_is_seeded_and_reproducible() -> None:
    values = [D(v) / 100 for v in (1, -2, 3, 1, -1, 2, 0, 4, -3, 2, 1, -1)]
    run = lambda spec: bootstrap_interval(  # noqa: E731
        "mean",
        values,
        lambda v: sum(v, D(0)) / len(v),
        spec,
        method="stationary",
        minimum=3,
    )
    a, b = run(SPEC), run(SPEC)
    assert a == b
    assert a.low is not None and a.high is not None and a.low <= a.point <= a.high  # type: ignore[operator]
    other = run(PerformanceSpec(period=HOUR, resamples=200, seed=8))
    assert other != a
    assert a.block_length == default_block_length(len(values)) == 2
    assert a.method.startswith("stationary")


def test_bootstrap_undefined_cases_are_explicit() -> None:
    mean = lambda v: sum(v, D(0)) / len(v)  # noqa: E731
    small = bootstrap_interval("m", [D(1), D(2)], mean, SPEC, method="iid", minimum=3)
    assert small.low is None and "insufficient_sample" in (small.undefined_reason or "")
    flat = [D("0.01")] * 10
    constant = bootstrap_interval(
        "sharpe", flat, lambda v: sharpe_ratio(v, SPEC), SPEC, method="stationary", minimum=3
    )
    assert constant.undefined_reason == "statistic_undefined_on_the_sample"


def test_block_bootstrap_widens_the_interval_for_dependent_returns() -> None:
    trend = [D("0.01")] * 15 + [D("-0.01")] * 15  # strongly serially dependent
    mean = lambda v: sum(v, D(0)) / len(v)  # noqa: E731
    wide = bootstrap_interval(
        "m",
        trend,
        mean,
        PerformanceSpec(resamples=400, block_length=10),
        method="stationary",
        minimum=3,
    )
    iid = bootstrap_interval(
        "m", trend, mean, PerformanceSpec(resamples=400), method="iid", minimum=3
    )
    assert wide.low is not None and wide.high is not None
    assert iid.low is not None and iid.high is not None
    assert wide.high - wide.low > iid.high - iid.low


# ------------------------------------------------------------------- benchmarks


def test_buy_and_hold_uses_the_same_costs_and_equal_weights() -> None:
    model = ExecutionModel()
    times = [T + HOUR * i for i in range(3)]
    marks = {"a": [D(100), D(110), D(121)], "b": [D(50), D(50), D(50)]}
    points = bench.buy_and_hold(times, marks, model, D(1000))
    factor = (1 + D("0.0005") + D("0.0005")) * (1 + D("0.001"))
    qa, qb = D(500) / (D(100) * factor), D(500) / (D(50) * factor)
    assert points[0].equity == D(1000)
    assert abs(points[1].equity - (qa * 110 + qb * 50)) < D("1e-9")
    assert points[1].equity < D(1000) * (D("0.05") + D(1))  # costs came out of the return
    with pytest.raises(SeriesError):
        bench.buy_and_hold(times, {"a": [D(1)]}, model, D(1000))


def test_cash_and_exposure_matched_benchmarks() -> None:
    model = ExecutionModel()
    times = [T + HOUR * i for i in range(4)]
    hold = bench.buy_and_hold(times, {"a": [D(100), D(110), D(99), D(99)]}, model, D(1000))
    cash = bench.cash_only(times, D(1000), SPEC)
    assert {p.equity for p in cash} == {D(1000)}
    full = bench.exposure_matched(hold, D(1), SPEC)
    assert [p.equity for p in full][0] == D(1000)
    assert abs(full[1].equity - hold[1].equity) < D("1e-20")
    half = bench.exposure_matched(hold, D("0.5"), SPEC)
    r = period_returns(hold, SPEC)
    assert abs(half[1].equity - D(1000) * (1 + D("0.5") * r[0])) < D("1e-20")
    with pytest.raises(SeriesError):
        bench.exposure_matched(hold, D("1.5"), SPEC)


def test_comparison_reports_excess_without_a_verdict() -> None:
    strategy = curve(["100", "101", "103", "102", "105", "106"])
    benchmark = curve(["100", "100", "101", "101", "102", "103"])
    metrics, interval = bench.compare(strategy, benchmark, SPEC, name="x")
    by = {m.name: m for m in metrics}
    assert by["x:excess_total_return"].value == D("0.06") - D("0.03")
    assert by["x:benchmark_return"].value == D("0.03")
    assert interval.statistic == "x:mean_excess_per_period"
    with pytest.raises(SeriesError):
        bench.compare(strategy, curve(["100"] * 5), SPEC, name="x")


# ------------------------------------------------------------------ experiments


def _experiment() -> tuple[ExperimentManifest, ExperimentInputs, ExecutionModel]:
    model = ExecutionModel()
    values = ["1000", "1000", "1010", "1004", "1020", "1015", "1030", "1032"]
    points = tuple(
        EquityPoint(as_of=T + HOUR * i, equity=D(v), gross=D(0 if i in (0, 7) else 400))
        for i, v in enumerate(values)
    )
    fills = (
        fill("o1", "buy", "1", "100.1", 70, ref="100", fee="0.1"),
        fill("c1", "sell", "1", "104.9", 130, ref="105", fee="0.1"),
        fill("o2", "sell", "2", "100", 190, ref="100", fee="0.2"),
        fill("c2", "buy", "2", "98", 250, ref="98", fee="0.2"),
    )
    manifest = ExperimentManifest(
        name="synthetic-case",
        dataset_mode="reconstructed",
        dataset_manifest_hash="a" * 64,
        strategy_versions=("trend-following@1",),
        risk_policy_fingerprint="b" * 64,
        feature_version="synthetic",
        execution_model_fingerprint=model.fingerprint(),
        parameters=(("horizon", "1h"),),
        universe=(KEY,),
        window_start=points[0].as_of,
        window_end=points[-1].as_of,
        initial_cash=D(1000),
        regime_vocabulary=("trend", "range"),
        regime_rule="label recorded at the entry decision",
        spec=SPEC,
    )
    marks = {KEY: tuple(D(p) for p in ("100", "101", "102", "100", "99", "98", "99", "99"))}
    inputs = ExperimentInputs(
        points=points,
        fills=fills,
        marks=marks,
        regimes={f"{KEY}#1": "trend", f"{KEY}#2": "range"},
    )
    return manifest, inputs, model


def test_experiment_report_is_reproducible_and_never_approves() -> None:
    manifest, inputs, model = _experiment()
    report = run_experiment(manifest, inputs, model)
    again = run_experiment(manifest, inputs, model)
    assert report == again and report.report_hash == again.report_hash != ""
    assert reproduces(report, inputs, model)
    assert report.approval == "not_assessed"
    assert report.manifest.claim.startswith("simulated")
    assert report.decomposition_residual == 0
    assert report.metric("closed_trades").value == 2
    assert report.metric("net_pnl").value == D("4.6") + D("3.6")
    assert any("not real performance" in c for c in report.caveats)
    assert any("small sample" in c for c in report.caveats)
    assert {g.group for g in report.groups} == {"long", "short", "trend", "range", "unlabeled"}
    assert report.comparisons == len(report.groups) + len(report.benchmarks)
    assert {b.name for b in report.benchmarks} == {"buy_and_hold", "cash", "exposure_matched"}
    long, short = (g for g in report.groups if g.dimension == "side")
    assert (long.trades, short.trades) == (1, 1)
    unlabeled = next(g for g in report.groups if g.group == "unlabeled")
    assert unlabeled.trades == 0


def test_experiment_hash_changes_with_inputs_seed_and_manifest() -> None:
    manifest, inputs, model = _experiment()
    report = run_experiment(manifest, inputs, model)
    changed = ExperimentInputs(
        points=(
            *inputs.points[:-1],
            EquityPoint(as_of=inputs.points[-1].as_of, equity=D(1033), gross=D(0)),
        ),
        fills=inputs.fills,
        marks=inputs.marks,
        regimes=inputs.regimes,
    )
    assert not reproduces(report, changed, model)
    reseeded = manifest.model_copy(update={"spec": SPEC.model_copy(update={"seed": 8})})
    assert run_experiment(reseeded, inputs, model).report_hash != report.report_hash
    tampered = report.model_copy(update={"approval": "not_assessed", "comparisons": 99})
    assert not reproduces(tampered, inputs, model)


def test_experiment_inputs_must_match_the_manifest() -> None:
    manifest, inputs, model = _experiment()
    with pytest.raises(ExperimentError, match="execution model"):
        run_experiment(manifest, inputs, ExecutionModel(intrabar="favorable"))
    with pytest.raises(ExperimentError, match="universe"):
        run_experiment(manifest, ExperimentInputs(inputs.points, inputs.fills, {}), model)
    with pytest.raises(ExperimentError, match="vocabulary"):
        run_experiment(
            manifest,
            ExperimentInputs(
                inputs.points, inputs.fills, inputs.marks, regimes={f"{KEY}#1": "bull"}
            ),
            model,
        )
    with pytest.raises(ExperimentError, match="window"):
        run_experiment(
            manifest,
            ExperimentInputs(inputs.points[:-1], inputs.fills, inputs.marks),
            model,
        )
    with pytest.raises(ExperimentError, match="outside the declared universe"):
        stray = fill("z", "buy", "1", "1", 10, key="ETHUSDT")
        run_experiment(
            manifest, ExperimentInputs(inputs.points, (*inputs.fills, stray), inputs.marks), model
        )
    with pytest.raises(ValidationError):
        ExperimentManifest(**{**manifest.model_dump(), "regime_rule": None})
    with pytest.raises(ValidationError):
        ExperimentManifest(**{**manifest.model_dump(), "purpose": "confirmatory"})


def test_report_comparison_requires_a_common_base() -> None:
    manifest, inputs, model = _experiment()
    left = run_experiment(manifest, inputs, model)
    other_inputs = ExperimentInputs(
        points=tuple(
            EquityPoint(as_of=p.as_of, equity=p.equity + (i if i else 0), gross=p.gross)
            for i, p in enumerate(inputs.points)
        ),
        fills=inputs.fills,
        marks=inputs.marks,
        regimes=inputs.regimes,
    )
    right = run_experiment(manifest, other_inputs, model)
    comparison = compare_reports(left, right)
    assert comparison.comparable and not comparison.reasons
    assert any(d.name == "net_return" and d.delta > 0 for d in comparison.deltas)
    moved = manifest.model_copy(update={"dataset_manifest_hash": "c" * 64})
    broken = compare_reports(left, run_experiment(moved, inputs, model))
    assert not broken.comparable and broken.reasons == ("differs: dataset",)
    assert broken.deltas == ()
    assert "no approval" in comparison.note


def test_undefined_and_utc_normalization_survive_serialization() -> None:
    manifest, inputs, model = _experiment()
    report = run_experiment(manifest, inputs, model)
    restored = type(report).model_validate_json(report.model_dump_json())
    assert restored.report_hash == report.report_hash == restored.compute_hash()
    assert report.generated_for == manifest.window_end.astimezone(UTC)
    assert isinstance(report.generated_for, datetime)


# ------------------------------------------------------------ risk cost alignment


def test_risk_policy_cost_can_be_aligned_to_the_simulator() -> None:
    model = ExecutionModel()
    default = RiskPolicy()
    assert risk_cost_gap(default, model) > 0  # the 05.2 finding: the default under-budgets
    aligned = aligned_risk_policy(default, model, expected_participation=model.max_participation)
    assert aligned.fee_rate == D("0.001")
    assert aligned.slippage_rate == D("0.0005") + D("0.0005") + D("0.1") * D("0.1")
    assert risk_cost_gap(aligned, model) == 0
    small = aligned_risk_policy(default, model, expected_participation=D("0.001"))
    assert small.slippage_rate == D("0.0010") + D("0.0001")
    assert small.fingerprint() != default.fingerprint()
    with pytest.raises(ValueError):
        aligned_risk_policy(default, model, expected_participation=D("0.5"))


# ----------------------------------------------------------- budgets and invariants


def test_budget_metrics_count_overruns_against_each_trade_budget() -> None:
    trades = _trades_from_pnls(["10", "-5", "-12", "-9"])
    ids = [t.trade_id for t in trades]
    budgets = {ids[1]: D(10), ids[2]: D(10), ids[3]: D(9), "other#1": D(1)}
    metrics = budget_metrics(trades, budgets)
    assert get(metrics, "budgeted_trades").value == 3
    assert get(metrics, "trades_over_budget").value == 1  # 12 > 10; 9 == 9 is not over
    assert get(metrics, "worst_loss_to_budget").value == D("1.2")
    none = budget_metrics(_trades_from_pnls(["5"]), {})
    assert get(none, "worst_loss_to_budget").undefined_reason == "no_budgeted_losses"
    with pytest.raises(SeriesError):
        budget_metrics(trades, {ids[1]: D(0)})


@settings(max_examples=60, deadline=None)
@given(
    st.lists(
        st.tuples(
            st.sampled_from(["buy", "sell"]),
            st.integers(min_value=1, max_value=5),
            st.integers(min_value=90, max_value=110),
            st.integers(min_value=-2, max_value=2),
        ),
        min_size=2,
        max_size=14,
    )
)
def test_gross_slippage_fees_always_add_up_to_net(
    steps: list[tuple[str, int, int, int]],
) -> None:
    fills = [
        fill(
            f"f{i}",
            side,
            str(qty),
            str(price + slip),
            i * 10 + 5,
            ref=str(price),
            fee=str(D(qty) * D("0.01")),
        )
        for i, (side, qty, price, slip) in enumerate(steps)
    ]
    book = build_trades(fills)
    for trade in book.trades:
        residual = trade.gross_pnl - trade.slippage - trade.fees + trade.funding - trade.net_pnl
        assert abs(residual) < D("1e-40")  # 60-digit context rounds the average cost
        assert trade.quantity > 0 and trade.fills >= 2
        assert trade.mae >= 0 and trade.mfe >= 0
    position = sum((f.signed_quantity for f in fills), D(0))
    assert (position != 0) == bool(book.open_positions)


def test_review_fixes_digest_orphan_ids_and_undefined_largest_loss() -> None:
    manifest, inputs, model = _experiment()
    maker = inputs.fills[0].model_copy(update={"liquidity": "maker"})
    other = ExperimentInputs(inputs.points, (maker, *inputs.fills[1:]), inputs.marks)
    assert other.digest() != ExperimentInputs(inputs.points, inputs.fills, inputs.marks).digest()
    with pytest.raises(ExperimentError, match="not a closed trade"):
        run_experiment(
            manifest,
            ExperimentInputs(
                inputs.points, inputs.fills, inputs.marks, budgets={f"{KEY}#99": D(1)}
            ),
            model,
        )
    wins = trade_metrics(_trades_from_pnls(["1", "2", "3"]), SPEC)
    assert get(wins, "largest_loss").undefined_reason == "no_losing_trades"
    values = [D(i) / 100 for i in range(-10, 10)]
    interval = bootstrap_interval(
        "m", values, lambda v: sum(v, D(0)) / len(v), SPEC, method="iid", minimum=3
    )
    assert interval.low is not None and interval.high is not None
