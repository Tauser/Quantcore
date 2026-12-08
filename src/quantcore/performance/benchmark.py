"""Benchmarks on the same universe, window and costs as the strategy (F5.3).

* ``buy_and_hold``: equal weight across the declared universe, bought at the first mark
  with the execution model's costs (half spread, slippage, taker fee; no impact, since
  the participation of a passive holder is unknown), then held. Marked, not liquidated,
  exactly like the strategy's open positions.
* ``cash``: stays in cash and earns the declared risk-free rate.
* ``exposure_matched``: the buy-and-hold return scaled by the strategy's mean gross
  exposure, the rest in cash. It is computed **after** the strategy ran and is a
  descriptive yardstick for "what the market contributed at that exposure", not a
  tradable alternative.

``compare`` reports the excess return over the benchmark with a block-bootstrap interval;
it is a comparison, not a verdict: nothing here approves a strategy.
"""

from collections.abc import Mapping, Sequence
from datetime import datetime
from decimal import Decimal, localcontext

from quantcore.execution.model import CONTEXT, ExecutionModel
from quantcore.performance.bootstrap import bootstrap_interval
from quantcore.performance.contracts import (
    EquityPoint,
    Interval,
    Metric,
    PerformanceSpec,
    Reliability,
)
from quantcore.performance.metrics import (
    SeriesError,
    defined,
    mean,
    per_period_rate,
    period_returns,
    sample_stdev,
    total_return,
    undefined,
)

_ZERO = Decimal(0)
_ONE = Decimal(1)


def buy_and_hold(
    times: Sequence[datetime],
    marks: Mapping[str, Sequence[Decimal]],
    model: ExecutionModel,
    cash: Decimal,
) -> tuple[EquityPoint, ...]:
    """Equal-weight buy-and-hold; ``marks[key][i]`` is the mark at ``times[i]``."""

    if not marks or len(times) < 2:
        raise SeriesError("a benchmark needs at least one instrument and two samples")
    if cash <= 0:
        raise SeriesError("benchmark cash must be positive")
    for key, series in marks.items():
        if len(series) != len(times) or any(p <= 0 for p in series):
            raise SeriesError(f"{key}: marks must be positive and aligned with the samples")
    keys = sorted(marks)
    with localcontext(CONTEXT):
        entry_factor = (_ONE + model.half_spread_rate + model.slippage_rate) * (
            _ONE + model.taker_fee_rate
        )
        quantity = {k: cash / Decimal(len(keys)) / (marks[k][0] * entry_factor) for k in keys}
        points = [EquityPoint(as_of=times[0], equity=cash, gross=_ZERO)]
        for i in range(1, len(times)):
            gross = sum((quantity[k] * marks[k][i] for k in keys), _ZERO)
            points.append(EquityPoint(as_of=times[i], equity=gross, gross=gross))
    return tuple(points)


def cash_only(
    times: Sequence[datetime], cash: Decimal, spec: PerformanceSpec
) -> tuple[EquityPoint, ...]:
    with localcontext(CONTEXT):
        rate = per_period_rate(spec)
        equity = cash
        points = []
        for at in times:
            points.append(EquityPoint(as_of=at, equity=equity, gross=_ZERO))
            equity = equity * (_ONE + rate)
    return tuple(points)


def exposure_matched(
    hold: Sequence[EquityPoint],
    exposure: Decimal,
    spec: PerformanceSpec,
) -> tuple[EquityPoint, ...]:
    """``exposure`` of the buy-and-hold return per period plus the rest at the risk-free rate."""

    if not 0 <= exposure <= 1:
        raise SeriesError("matched exposure must lie in [0, 1] (no leverage in the yardstick)")
    returns = period_returns(hold, spec)
    with localcontext(CONTEXT):
        rate = per_period_rate(spec)
        equity = hold[0].equity
        points = [EquityPoint(as_of=hold[0].as_of, equity=equity, gross=_ZERO)]
        for point, r in zip(hold[1:], returns, strict=True):
            equity = equity * (_ONE + exposure * r + (_ONE - exposure) * rate)
            points.append(EquityPoint(as_of=point.as_of, equity=equity, gross=exposure * equity))
    return tuple(points)


def compare(
    strategy: Sequence[EquityPoint],
    benchmark: Sequence[EquityPoint],
    spec: PerformanceSpec,
    *,
    name: str,
) -> tuple[tuple[Metric, ...], Interval]:
    """Excess return of ``strategy`` over ``benchmark`` on the same timestamps."""

    if [p.as_of for p in strategy] != [p.as_of for p in benchmark]:
        raise SeriesError("strategy and benchmark must share the same timestamps")
    mine = period_returns(strategy, spec)
    theirs = period_returns(benchmark, spec)
    excess = [a - b for a, b in zip(mine, theirs, strict=True)]
    n = len(excess)
    small: Reliability = "ok" if n >= spec.min_returns else "small_sample"
    with localcontext(CONTEXT):
        metrics = [
            defined(
                f"{name}:excess_total_return",
                total_return(strategy) - total_return(benchmark),
                n=n,
                reliability=small,
                definition="strategy net_return minus benchmark net_return",
            ),
            defined(f"{name}:benchmark_return", total_return(benchmark), n=n, reliability=small),
            defined(f"{name}:mean_excess_per_period", mean(excess), n=n, reliability=small),
        ]
        if n >= 2:
            tracking = sample_stdev(excess)
            if tracking > Decimal("1e-40"):
                metrics.append(
                    defined(
                        f"{name}:information_ratio",
                        mean(excess) / tracking,
                        n=n,
                        reliability=small,
                        definition="mean excess over its stdev, per period",
                    )
                )
            else:
                metrics.append(undefined(f"{name}:information_ratio", "zero_tracking_error", n=n))
        else:
            metrics.append(undefined(f"{name}:information_ratio", "insufficient_returns", n=n))
    interval = bootstrap_interval(
        f"{name}:mean_excess_per_period",
        excess,
        lambda values: mean(values),
        spec,
        method="stationary",
        minimum=spec.min_returns,
    )
    return tuple(metrics), interval
