"""Moving averages seeded from closed candles."""

from collections.abc import Mapping
from decimal import Decimal
from math import isqrt

from quantcore.quantitative.indicator_types import (
    IndicatorBar,
    IndicatorDefinition,
    Parameter,
    WarmUp,
)
from quantcore.quantitative.metrics import calculate

_PRICE = {"value": "price"}
DEFINITIONS = {
    "sma": IndicatorDefinition(
        "Arithmetic mean of the last period closes.", {"period": 20}, _PRICE
    ),
    "wma": IndicatorDefinition("Linear weights 1 through period.", {"period": 20}, _PRICE),
    "ema": IndicatorDefinition("SMA seed then alpha=2/(period+1).", {"period": 20}, _PRICE),
    "rma": IndicatorDefinition("SMA seed then Wilder alpha=1/period.", {"period": 14}, _PRICE),
    "dema": IndicatorDefinition("2*EMA-EMA(EMA), each with SMA seed.", {"period": 20}, _PRICE),
    "tema": IndicatorDefinition("3*EMA-3*EMA(EMA)+third EMA.", {"period": 20}, _PRICE),
    "hma": IndicatorDefinition(
        "WMA(sqrt(period), 2*WMA(floor(period/2))-WMA(period)); integer square root.",
        {"period": 20},
        _PRICE,
    ),
    "macd": IndicatorDefinition(
        "Fast EMA minus slow EMA; signal EMA of the spread; histogram is their difference.",
        {"fast": 12, "slow": 26, "signal": 9},
        {"macd": "price", "signal": "price", "histogram": "price"},
    ),
}


def _weighted(values: tuple[Decimal, ...]) -> Decimal:
    return calculate(
        "weighted_mean", values, other=tuple(Decimal(index) for index in range(1, len(values) + 1))
    )


def _smooth(
    values: tuple[Decimal, ...], period: int, *, wilder: bool = False
) -> tuple[Decimal, ...]:
    if len(values) < period:
        raise WarmUp("moving average seed is incomplete")
    alpha = Decimal(1) / period if wilder else Decimal(2) / (period + 1)
    result = [calculate("mean", values[:period])]
    for value in values[period:]:
        previous = result[-1]
        result.append(previous + alpha * (value - previous))
    return tuple(result)


def _hull(values: tuple[Decimal, ...], period: int) -> Decimal:
    final = isqrt(period)
    if len(values) < period + final - 1:
        raise WarmUp("Hull average seed is incomplete")
    half = max(1, period // 2)
    return _weighted(
        tuple(
            2 * _weighted(values[end - half : end]) - _weighted(values[end - period : end])
            for end in range(len(values) - final + 1, len(values) + 1)
        )
    )


def compute(
    name: str, bars: tuple[IndicatorBar, ...], parameters: Mapping[str, Parameter]
) -> dict[str, Decimal]:
    if name not in DEFINITIONS:
        raise KeyError(name)
    prices = tuple(bar.close for bar in bars)
    if name == "macd":
        fast, slow, signal = (int(parameters[key]) for key in ("fast", "slow", "signal"))
        if not fast < slow:
            raise ValueError("MACD requires fast < slow")
        short = _smooth(prices, fast)
        long = _smooth(prices, slow)
        spread = tuple(left - right for left, right in zip(short[slow - fast :], long, strict=True))
        signal_value = _smooth(spread, signal)[-1]
        return {"macd": spread[-1], "signal": signal_value, "histogram": spread[-1] - signal_value}
    period = int(parameters["period"])
    if len(prices) < period:
        raise WarmUp("moving average window is incomplete")
    if name == "sma":
        return {"value": calculate("mean", prices[-period:])}
    if name == "wma":
        return {"value": _weighted(prices[-period:])}
    if name == "hma":
        return {"value": _hull(prices, period)}
    first = _smooth(prices, period, wilder=name == "rma")
    if name in ("ema", "rma"):
        return {"value": first[-1]}
    second = _smooth(first, period)
    if name == "dema":
        return {"value": 2 * first[-1] - second[-1]}
    third = _smooth(second, period)
    return {"value": 3 * (first[-1] - second[-1]) + third[-1]}
