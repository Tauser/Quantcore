"""Volatility and price channels on contiguous, finalized candles.

All windows include the latest candle. Annual volatilities are ratios. The
default periods per year assumes one-minute observations and 365 days of 24/7
trading. Override it for a different cadence or trading calendar (e.g. 365
for daily crypto, 252 for a convention of 252 daily equity sessions).
"""

from collections.abc import Mapping
from decimal import Decimal
from itertools import pairwise

from quantcore.quantitative.indicator_averages import smooth
from quantcore.quantitative.indicator_types import (
    IndicatorBar,
    IndicatorDefinition,
    Parameter,
    WarmUp,
)
from quantcore.quantitative.metrics import calculate

_PRICE = {"value": "price"}
_BANDS = {"lower": "price", "middle": "price", "upper": "price"}
_BOLLINGER: dict[str, Parameter] = {"period": 20, "multiplier": Decimal(2)}
_ANNUALIZED: dict[str, Parameter] = {"period": 20, "periods_per_year": Decimal(525600)}

DEFINITIONS: dict[str, IndicatorDefinition] = {
    "true_range": IndicatorDefinition(
        "max(H-L, |H-prevC|, |L-prevC|), starting with the second candle.", {}, _PRICE
    ),
    "atr": IndicatorDefinition(
        "Wilder average of TR, seeded by the mean of the first n TRs (n+1 bars).",
        {"period": 14},
        _PRICE,
    ),
    "atr_percent": IndicatorDefinition(
        "100 * Wilder ATR(n) / latest close, seeded with n TRs (n+1 bars).",
        {"period": 14},
        {"value": "percent"},
    ),
    "rolling_std": IndicatorDefinition(
        "Population standard deviation of the latest n closes.", {"period": 20}, _PRICE
    ),
    "bollinger_bands": IndicatorDefinition(
        "Mean of n closes with bands at +/- multiplier * population std of those closes.",
        _BOLLINGER,
        _BANDS,
    ),
    "bollinger_bandwidth": IndicatorDefinition(
        "100 * (upper-lower) / middle, using n-close population Bollinger bands.",
        _BOLLINGER,
        {"value": "percent"},
    ),
    "bollinger_percent_b": IndicatorDefinition(
        "(close-lower)/(upper-lower) in n-close population Bollinger bands; flat bands undefined.",
        _BOLLINGER,
        {"value": "ratio"},
    ),
    "keltner": IndicatorDefinition(
        "SMA-seeded EMA(close, period) +/- multiplier * Wilder ATR(atr_period); "
        "requires max(period, atr_period+1) bars.",
        {"period": 20, "atr_period": 10, "multiplier": Decimal(2)},
        _BANDS,
    ),
    "donchian": IndicatorDefinition(
        "Lowest low and highest high over the latest n bars, with midpoint (upper+lower)/2.",
        {"period": 20},
        _BANDS,
    ),
    "historical_volatility": IndicatorDefinition(
        "Sample std of n close-to-close log returns * sqrt(periods_per_year), "
        "n>=2, n+1 bars. Default calendar: 365 days x 1440 minutes.",
        _ANNUALIZED,
        {"value": "ratio"},
    ),
    "realized_volatility": IndicatorDefinition(
        "sqrt(periods_per_year * sum(r^2)/n), r = n close-to-close log returns, "
        "n+1 bars. Default calendar: 365 days x 1440 minutes.",
        _ANNUALIZED,
        {"value": "ratio"},
    ),
}


def true_range(previous: IndicatorBar, current: IndicatorBar) -> Decimal:
    """Range of the current bar including any gap from the previous close."""
    return max(current.high, previous.close) - min(current.low, previous.close)


def average_true_range(bars: tuple[IndicatorBar, ...], period: int) -> Decimal:
    if len(bars) <= period:
        raise WarmUp("ATR requires a prior close and a full window of true ranges")
    ranges = tuple(true_range(previous, current) for previous, current in pairwise(bars))
    return smooth(ranges, period, wilder=True)[-1]


def _period(parameters: Mapping[str, Parameter], key: str = "period") -> int:
    value = parameters[key]
    if type(value) is not int or value < 1:
        raise ValueError(f"{key} must be a positive integer")
    return value


def _positive_decimal(parameters: Mapping[str, Parameter], key: str) -> Decimal:
    value = parameters[key]
    if not isinstance(value, Decimal) or not value.is_finite() or value <= 0:
        raise ValueError(f"{key} must be a positive finite Decimal")
    return value


def _annualized(
    name: str, bars: tuple[IndicatorBar, ...], period: int, periods_per_year: Decimal
) -> Decimal:
    if name == "historical_volatility" and period < 2:
        raise ValueError("sample volatility requires at least two returns")
    if len(bars) <= period:
        raise WarmUp("log returns require a prior close and a full return window")
    returns = tuple(
        calculate("log_return", (previous.close, current.close))
        for previous, current in pairwise(bars[-(period + 1) :])
    )
    if name == "historical_volatility":
        return calculate("std_sample", returns) * periods_per_year.sqrt()
    return (sum(r * r for r in returns) * periods_per_year / period).sqrt()


def compute(
    name: str, bars: tuple[IndicatorBar, ...], parameters: Mapping[str, Parameter]
) -> dict[str, Decimal]:
    if name not in DEFINITIONS:
        raise KeyError(name)
    if name == "true_range":
        if len(bars) < 2:
            raise WarmUp("true range requires a previous close")
        return {"value": true_range(bars[-2], bars[-1])}
    period = _period(parameters)
    if name in ("historical_volatility", "realized_volatility"):
        annualization = _positive_decimal(parameters, "periods_per_year")
        return {"value": _annualized(name, bars, period, annualization)}
    if name in ("atr", "atr_percent"):
        atr = average_true_range(bars, period)
        return {"value": atr if name == "atr" else 100 * atr / bars[-1].close}
    if len(bars) < period:
        raise WarmUp("price window is incomplete")
    window = bars[-period:]
    if name == "donchian":
        lower, upper = min(bar.low for bar in window), max(bar.high for bar in window)
        return {"lower": lower, "middle": (lower + upper) / 2, "upper": upper}
    if name == "keltner":
        multiplier = _positive_decimal(parameters, "multiplier")
        width = multiplier * average_true_range(bars, _period(parameters, "atr_period"))
        middle = smooth(tuple(bar.close for bar in bars), period)[-1]
    else:
        closes = tuple(bar.close for bar in window)
        deviation = calculate("std_population", closes)
        if name == "rolling_std":
            return {"value": deviation}
        middle = calculate("mean", closes)
        width = _positive_decimal(parameters, "multiplier") * deviation
        if name == "bollinger_bandwidth":
            return {"value": 200 * width / middle}
        if name == "bollinger_percent_b":
            if not width:
                raise ValueError("percent B requires a positive band width")
            return {"value": ((closes[-1] - middle) / width + 1) / 2}
    return {"lower": middle - width, "middle": middle, "upper": middle + width}
