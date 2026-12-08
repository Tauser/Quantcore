"""Metrics of an equity curve and of closed trades (F5.3), with undefined cases explicit.

Every function is pure and exact (Decimal). A figure that cannot be defined (no trade,
no loss, zero volatility, a window too short to annualize) is a ``Metric`` with a reason,
never zero. Small samples are flagged, not hidden. Simulated results only.
"""

from collections.abc import Mapping, Sequence
from datetime import timedelta
from decimal import Decimal, localcontext

from quantcore.execution.model import CONTEXT
from quantcore.execution.orders import Fill
from quantcore.performance.contracts import (
    EquityPoint,
    Metric,
    PerformanceSpec,
    Reliability,
    Trade,
)

_ZERO = Decimal(0)
_ONE = Decimal(1)
ZERO_VOLATILITY = Decimal("1e-40")


class SeriesError(ValueError):
    """The equity series is not a regular, ordered series of the declared period."""


def defined(
    name: str,
    value: Decimal,
    *,
    unit: str = "ratio",
    n: int = 0,
    reliability: Reliability = "ok",
    definition: str | None = None,
) -> Metric:
    return Metric(
        name=name,
        value=value,
        unit=unit,
        n=n,
        reliability=reliability,
        definition=definition,
    )


def undefined(
    name: str, reason: str, *, unit: str = "ratio", n: int = 0, definition: str | None = None
) -> Metric:
    return Metric(
        name=name, value=None, undefined_reason=reason, unit=unit, n=n, definition=definition
    )


def mean(values: Sequence[Decimal]) -> Decimal:
    return sum(values, _ZERO) / len(values)


def sample_stdev(values: Sequence[Decimal]) -> Decimal:
    """Sample (n-1) standard deviation; zero for a constant series."""

    average = mean(values)
    return (sum(((v - average) ** 2 for v in values), _ZERO) / (len(values) - 1)).sqrt()


def period_returns(points: Sequence[EquityPoint], spec: PerformanceSpec) -> tuple[Decimal, ...]:
    """``equity[t] / equity[t-1] - 1``; the samples must be exactly one period apart."""

    if len(points) < 2:
        raise SeriesError("an equity series needs at least two samples")
    for before, after in zip(points, points[1:], strict=False):
        if after.as_of - before.as_of != spec.period:
            raise SeriesError(
                f"samples {before.as_of.isoformat()} and {after.as_of.isoformat()} are not "
                f"one period ({spec.period}) apart"
            )
    with localcontext(CONTEXT):
        return tuple(b.equity / a.equity - _ONE for a, b in zip(points, points[1:], strict=False))


def total_return(points: Sequence[EquityPoint]) -> Decimal:
    with localcontext(CONTEXT):
        return points[-1].equity / points[0].equity - _ONE


def per_period_rate(spec: PerformanceSpec) -> Decimal:
    return spec.risk_free_annual / spec.periods_per_year


def sharpe_ratio(returns: Sequence[Decimal], spec: PerformanceSpec) -> Decimal | None:
    """Mean excess return over its sample standard deviation, per period; ``None`` if flat."""

    if len(returns) < 2:
        return None
    with localcontext(CONTEXT):
        rate = per_period_rate(spec)
        excess = [r - rate for r in returns]
        deviation = sample_stdev(excess)
        if deviation <= ZERO_VOLATILITY:
            return None
        return mean(excess) / deviation


def sortino_ratio(returns: Sequence[Decimal], spec: PerformanceSpec) -> Decimal | None:
    """Mean excess return over the target downside deviation, per period."""

    if not returns:
        return None
    with localcontext(CONTEXT):
        rate = per_period_rate(spec)
        shortfall = [min(r - rate, _ZERO) for r in returns]
        downside = (sum((s * s for s in shortfall), _ZERO) / len(shortfall)).sqrt()
        if downside <= ZERO_VOLATILITY:
            return None
        return mean([r - rate for r in returns]) / downside


def annualization_ok(points: Sequence[EquityPoint], spec: PerformanceSpec) -> bool:
    return points[-1].as_of - points[0].as_of >= spec.min_annualization_window


def _annualize_return(total: Decimal, periods: int, spec: PerformanceSpec) -> Decimal:
    with localcontext(CONTEXT):
        return ((_ONE + total).ln() * spec.periods_per_year / Decimal(periods)).exp() - _ONE


class Drawdown:
    """Peak-to-trough analysis; the first sample is the first peak."""

    def __init__(self, points: Sequence[EquityPoint], spec: PerformanceSpec) -> None:
        with localcontext(CONTEXT):
            peak = points[0].equity
            peak_index = 0
            self.max_depth = _ZERO
            self.max_duration = 0
            self.longest = 0
            self.max_recovered = True
            self.current = _ZERO
            episode_depth = _ZERO
            for index, point in enumerate(points):
                if point.equity >= peak:
                    if episode_depth > 0:
                        self._close(index - peak_index, episode_depth, recovered=True)
                    peak, peak_index, episode_depth = point.equity, index, _ZERO
                else:
                    episode_depth = max(episode_depth, _ONE - point.equity / peak)
            if episode_depth > 0:
                self._close(len(points) - 1 - peak_index, episode_depth, recovered=False)
            self.current = _ONE - points[-1].equity / peak
        self.period = spec.period

    def _close(self, length: int, depth: Decimal, *, recovered: bool) -> None:
        self.longest = max(self.longest, length)
        if depth > self.max_depth:
            self.max_depth, self.max_duration, self.max_recovered = depth, length, recovered


def equity_metrics(
    points: Sequence[EquityPoint],
    spec: PerformanceSpec,
    *,
    gross_points: Sequence[EquityPoint] | None = None,
) -> tuple[Metric, ...]:
    """Return, risk-adjusted, drawdown and exposure figures of one equity curve.

    ``gross_points`` is the same curve before fees and slippage (see
    ``gross_equity_points``); with it the gross return and the cost drag are reported.
    """

    returns = period_returns(points, spec)
    n = len(returns)
    small: Reliability = "ok" if n >= spec.min_returns else "small_sample"
    annual = annualization_ok(points, spec)
    horizon = f"window shorter than {spec.min_annualization_window}: annualized figures undefined"
    sqrt_ppy = spec.periods_per_year.sqrt()
    out: list[Metric] = []
    total = total_return(points)
    out.append(
        defined("net_return", total, n=n, reliability=small, definition="equity[-1]/equity[0]-1")
    )
    if gross_points is not None:
        gross_total = total_return(gross_points)
        out.append(defined("gross_return", gross_total, n=n, reliability=small))
        out.append(
            defined(
                "cost_drag",
                gross_total - total,
                n=n,
                reliability=small,
                definition="gross_return - net_return (fees and slippage)",
            )
        )
    if annual:
        out.append(
            defined(
                "annualized_return",
                _annualize_return(total, n, spec),
                n=n,
                reliability=small,
                definition="(1+net_return)^(periods_per_year/n)-1",
            )
        )
    else:
        out.append(undefined("annualized_return", horizon, n=n))
    if n < 2:
        reason = "insufficient_returns"
        for name in ("volatility", "sharpe", "sortino", "annualized_sharpe", "annualized_sortino"):
            out.append(undefined(name, reason, n=n))
    else:
        with localcontext(CONTEXT):
            deviation = sample_stdev(returns)
        out.append(
            defined("volatility", deviation, n=n, reliability=small, definition="per-period stdev")
        )
        sharpe = sharpe_ratio(returns, spec)
        sortino = sortino_ratio(returns, spec)
        for name, value, reason in (
            ("sharpe", sharpe, "zero_volatility"),
            ("sortino", sortino, "no_downside_periods"),
        ):
            if value is None:
                out.append(undefined(name, reason, n=n))
                out.append(undefined(f"annualized_{name}", reason, n=n))
                continue
            out.append(defined(name, value, n=n, reliability=small, definition="per period"))
            if annual:
                with localcontext(CONTEXT):
                    scaled = value * sqrt_ppy
                out.append(defined(f"annualized_{name}", scaled, n=n, reliability=small))
            else:
                out.append(undefined(f"annualized_{name}", horizon, n=n))
    drawdown = Drawdown(points, spec)
    out.append(defined("max_drawdown", drawdown.max_depth, n=n, reliability=small))
    out.append(
        defined(
            "max_drawdown_duration",
            Decimal(drawdown.max_duration),
            unit="periods",
            n=n,
            definition="periods from the peak to its recovery (or to the end if unrecovered)",
        )
    )
    out.append(defined("longest_underwater", Decimal(drawdown.longest), unit="periods", n=n))
    out.append(defined("current_drawdown", drawdown.current, n=n))
    if drawdown.max_depth == 0:
        out.append(undefined("calmar", "no_drawdown", n=n))
        out.append(undefined("return_over_drawdown", "no_drawdown", n=n))
    else:
        with localcontext(CONTEXT):
            out.append(defined("return_over_drawdown", total / drawdown.max_depth, n=n))
            if annual:
                out.append(
                    defined(
                        "calmar",
                        _annualize_return(total, n, spec) / drawdown.max_depth,
                        n=n,
                        reliability=small,
                    )
                )
            else:
                out.append(undefined("calmar", horizon, n=n))
    with localcontext(CONTEXT):
        exposures = [p.gross / p.equity for p in points]
    out.append(
        defined(
            "time_in_market",
            Decimal(sum(1 for p in points if p.gross > 0)) / Decimal(len(points)),
            n=len(points),
            definition="share of samples holding any position",
        )
    )
    with localcontext(CONTEXT):
        out.append(defined("mean_gross_exposure", mean(exposures), n=len(points)))
    out.append(defined("max_gross_exposure", max(exposures), n=len(points)))
    return tuple(out)


def gross_equity_points(
    points: Sequence[EquityPoint], fills: Sequence[Fill]
) -> tuple[EquityPoint, ...]:
    """The curve with the fees and slippage of every fill known by each sample added back."""

    ordered = sorted(fills, key=lambda f: f.known_at)
    out: list[EquityPoint] = []
    index = 0
    paid = _ZERO
    with localcontext(CONTEXT):
        for point in points:
            while index < len(ordered) and ordered[index].known_at <= point.as_of:
                fill = ordered[index]
                side = 1 if fill.side == "buy" else -1
                paid += fill.fee + side * (fill.price - fill.reference_price) * fill.quantity
                index += 1
            out.append(
                EquityPoint(as_of=point.as_of, equity=point.equity + paid, gross=point.gross)
            )
    return tuple(out)


def _count_metric(name: str, value: int, n: int) -> Metric:
    return defined(name, Decimal(value), unit="count", n=n)


def trade_metrics(trades: Sequence[Trade], spec: PerformanceSpec) -> tuple[Metric, ...]:
    """Hit rate, profit factor, expectancy and loss figures of the closed trades.

    A win is ``net_pnl > 0``; a break-even trade is neither a win nor a loss. The profit
    factor is gross profit over gross loss of the net results (it needs a loss).
    """

    n = len(trades)
    small: Reliability = "ok" if n >= spec.min_trades else "small_sample"
    out = [_count_metric("closed_trades", n, n)]
    if n == 0:
        for name in (
            "hit_rate",
            "profit_factor",
            "expectancy",
            "expectancy_return",
            "average_win",
            "average_loss",
            "payoff_ratio",
            "mean_mae",
            "mean_mfe",
            "mean_holding_time",
            "largest_loss",
        ):
            out.append(undefined(name, "no_closed_trades"))
        out.append(_count_metric("max_consecutive_losses", 0, 0))
        for name in ("gross_pnl", "slippage_cost", "fees", "funding", "net_pnl"):
            out.append(defined(name, _ZERO, unit="quote_currency", n=0))
        return tuple(out)
    with localcontext(CONTEXT):
        wins = [t for t in trades if t.net_pnl > 0]
        losses = [t for t in trades if t.net_pnl < 0]
        profit = sum((t.net_pnl for t in wins), _ZERO)
        loss = -sum((t.net_pnl for t in losses), _ZERO)
        out.append(
            defined(
                "hit_rate",
                Decimal(len(wins)) / Decimal(n),
                n=n,
                reliability=small,
                definition="trades with net_pnl > 0 over closed trades",
            )
        )
        if loss > 0:
            out.append(defined("profit_factor", profit / loss, n=n, reliability=small))
        elif profit > 0:
            out.append(undefined("profit_factor", "no_losing_trades", n=n))
        else:
            out.append(undefined("profit_factor", "no_profit_and_no_loss", n=n))
        out.append(
            defined(
                "expectancy",
                mean([t.net_pnl for t in trades]),
                unit="quote_currency",
                n=n,
                reliability=small,
                definition="mean net PnL per closed trade",
            )
        )
        out.append(
            defined(
                "expectancy_return",
                mean([t.net_return for t in trades]),
                n=n,
                reliability=small,
                definition="mean net PnL over entry notional per closed trade",
            )
        )
        if wins:
            average_win = profit / Decimal(len(wins))
            out.append(defined("average_win", average_win, unit="quote_currency", n=n))
        else:
            average_win = None
            out.append(undefined("average_win", "no_winning_trades", n=n))
        if losses:
            average_loss = loss / Decimal(len(losses))
            out.append(defined("average_loss", average_loss, unit="quote_currency", n=n))
        else:
            average_loss = None
            out.append(undefined("average_loss", "no_losing_trades", n=n))
        if average_win is not None and average_loss is not None:
            out.append(defined("payoff_ratio", average_win / average_loss, n=n))
        else:
            out.append(undefined("payoff_ratio", "needs_a_win_and_a_loss", n=n))
        if losses:
            out.append(
                defined(
                    "largest_loss",
                    -min(t.net_pnl for t in trades),
                    unit="quote_currency",
                    n=n,
                )
            )
        else:
            out.append(undefined("largest_loss", "no_losing_trades", n=n))
        streak = best = 0
        for trade in sorted(trades, key=lambda t: (t.closed_at, t.trade_id)):
            streak = streak + 1 if trade.net_pnl < 0 else 0
            best = max(best, streak)
        out.append(_count_metric("max_consecutive_losses", best, n))
        out.append(defined("mean_mae", mean([t.mae for t in trades]), n=n))
        out.append(defined("mean_mfe", mean([t.mfe for t in trades]), n=n))
        hold = mean([Decimal((t.closed_at - t.opened_at) / timedelta(seconds=1)) for t in trades])
        out.append(defined("mean_holding_time", hold, unit="seconds", n=n))
        out.append(
            defined(
                "gross_pnl", sum((t.gross_pnl for t in trades), _ZERO), unit="quote_currency", n=n
            )
        )
        out.append(
            defined(
                "slippage_cost",
                sum((t.slippage for t in trades), _ZERO),
                unit="quote_currency",
                n=n,
            )
        )
        out.append(
            defined("fees", sum((t.fees for t in trades), _ZERO), unit="quote_currency", n=n)
        )
        out.append(
            defined("funding", sum((t.funding for t in trades), _ZERO), unit="quote_currency", n=n)
        )
        out.append(
            defined("net_pnl", sum((t.net_pnl for t in trades), _ZERO), unit="quote_currency", n=n)
        )
    return tuple(out)


def budget_metrics(trades: Sequence[Trade], budgets: Mapping[str, Decimal]) -> tuple[Metric, ...]:
    """Loss against the risk budget the Risk Engine set for each closed trade.

    Only trades with a budget count. A loss is ``-net_pnl`` of a losing trade (fees and
    slippage included); a trade is over budget when its loss exceeds the budget.
    """

    known = [(t, budgets[t.trade_id]) for t in trades if t.trade_id in budgets]
    n = len(known)
    out = [_count_metric("budgeted_trades", n, n)]
    if any(b <= 0 for _, b in known):
        raise SeriesError("a risk budget is positive")
    losses = [(-t.net_pnl / b) for t, b in known if t.net_pnl < 0]
    out.append(_count_metric("trades_over_budget", sum(1 for x in losses if x > 1), n))
    if losses:
        out.append(
            defined(
                "worst_loss_to_budget",
                max(losses),
                n=n,
                definition="largest loss over its risk budget (above 1 means over budget)",
            )
        )
    else:
        out.append(undefined("worst_loss_to_budget", "no_budgeted_losses", n=n))
    return tuple(out)


def activity_metrics(
    points: Sequence[EquityPoint], fills: Sequence[Fill], spec: PerformanceSpec
) -> tuple[Metric, ...]:
    """Fill count, traded notional, turnover and the liquidity mix of the fills."""

    del spec
    out = [_count_metric("fills", len(fills), len(fills))]
    with localcontext(CONTEXT):
        traded = sum((f.price * f.quantity for f in fills), _ZERO)
        average_equity = mean([p.equity for p in points])
        out.append(defined("traded_notional", traded, unit="quote_currency", n=len(fills)))
        out.append(
            defined(
                "turnover",
                traded / average_equity,
                n=len(fills),
                definition="traded notional over mean equity, for the whole window",
            )
        )
        if fills:
            makers = sum(1 for f in fills if f.liquidity == "maker")
            out.append(defined("maker_share", Decimal(makers) / Decimal(len(fills)), n=len(fills)))
        else:
            out.append(undefined("maker_share", "no_fills"))
    return tuple(out)
