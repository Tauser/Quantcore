"""Oscillators and returns with explicit undefined-domain handling."""

from collections.abc import Mapping
from decimal import Decimal
from fractions import Fraction
from itertools import pairwise

from quantcore.quantitative.indicator_averages import smooth
from quantcore.quantitative.indicator_types import (
    IndicatorBar,
    IndicatorDefinition,
    Parameter,
    WarmUp,
)
from quantcore.quantitative.metrics import calculate

ZERO = Decimal(0)
_PERCENT = {"value": "percent"}
_PAIR = {"k": "percent", "d": "percent"}
DEFINITIONS = {
    "rsi": IndicatorDefinition(
        "100*Wilder(gain)/(Wilder(gain)+Wilder(loss)).", {"period": 14}, _PERCENT
    ),
    "stochastic": IndicatorDefinition(
        "Fast %K from close in the high/low range; %D is the SMA of %K.",
        {"period": 14, "signal": 3},
        _PAIR,
    ),
    "stoch_rsi": IndicatorDefinition(
        "Fast %K from Wilder RSI in its rolling range; %D is the SMA of %K.",
        {"period": 14, "range_period": 14, "signal": 3},
        _PAIR,
    ),
    "roc": IndicatorDefinition("100*(close/close_period_ago-1).", {"period": 12}, _PERCENT),
    "momentum": IndicatorDefinition(
        "Close less close period bars ago.", {"period": 10}, {"value": "price"}
    ),
    "mfi": IndicatorDefinition(
        "100*positive typical-price money flow / total absolute money flow.",
        {"period": 14},
        _PERCENT,
    ),
    "cci": IndicatorDefinition(
        "(typical price - mean) / (0.015 * mean absolute deviation).",
        {"period": 20},
        {"value": "ratio"},
    ),
    "williams_r": IndicatorDefinition("Fast stochastic %K minus 100.", {"period": 14}, _PERCENT),
    "trix": IndicatorDefinition(
        "One-period percentage change of third SMA-seeded EMA.",
        {"period": 15},
        _PERCENT,
    ),
}


def typical(bar: IndicatorBar) -> Fraction:
    return (Fraction(bar.high) + Fraction(bar.low) + Fraction(bar.close)) / 3


def _decimal_ratio(value: Fraction) -> Decimal:
    return Decimal(value.numerator) / Decimal(value.denominator)


def _scaled(numerator: Decimal, denominator: Decimal) -> Decimal:
    if not denominator:
        raise ValueError("momentum denominator is zero")
    return 100 * numerator / denominator


def _rsi(values: tuple[Decimal, ...], period: int) -> tuple[Decimal | None, ...]:
    changes = [right - left for left, right in pairwise(values)]
    gains = smooth(tuple(max(change, ZERO) for change in changes), period, wilder=True)
    losses = smooth(tuple(max(-change, ZERO) for change in changes), period, wilder=True)
    return tuple(
        _scaled(up, up + down) if up or down else None
        for up, down in zip(gains, losses, strict=True)
    )


def rsi_series(values: tuple[Decimal, ...], period: int) -> tuple[Decimal | None, ...]:
    """Wilder RSI for each close from index ``period`` onward; None when undefined."""

    return _rsi(values, period)


def _position(last: Decimal, low: Decimal, high: Decimal) -> Decimal:
    return _scaled(last - low, high - low)


def _stochastic(bars: tuple[IndicatorBar, ...]) -> Decimal:
    return _position(bars[-1].close, min(bar.low for bar in bars), max(bar.high for bar in bars))


def _money_flow(bars: tuple[IndicatorBar, ...]) -> Decimal:
    typicals = [typical(bar) for bar in bars]
    positive = negative = Fraction(0)
    for (previous, current), bar in zip(pairwise(typicals), bars[1:], strict=True):
        flow = current * Fraction(bar.base_volume)
        if current > previous:
            positive += flow
        elif current < previous:
            negative += flow
    if not positive + negative:
        raise ValueError("MFI requires nonzero directional turnover")
    return _decimal_ratio(100 * positive / (positive + negative))


def compute(
    name: str, bars: tuple[IndicatorBar, ...], parameters: Mapping[str, Parameter]
) -> dict[str, Decimal]:
    period = int(parameters["period"])
    if len(bars) < period:
        raise WarmUp("momentum window is incomplete")
    closes = tuple(bar.close for bar in bars)
    if name in ("rsi", "stoch_rsi"):
        rsi = _rsi(closes, period)
        if name == "rsi":
            last = rsi[-1]
            if last is None:
                raise ValueError("RSI requires a nonzero gain or loss")
            return {"value": last}
        window, signal = (int(parameters[key]) for key in ("range_period", "signal"))
        if len(rsi) < window + signal - 1:
            raise WarmUp("stochastic RSI signal window is incomplete")
        raw = []
        for end in range(len(rsi) - signal + 1, len(rsi) + 1):
            values = tuple(value for value in rsi[end - window : end] if value is not None)
            if len(values) != window:
                raise ValueError("stochastic RSI base RSI is undefined")
            raw.append(_position(values[-1], min(values), max(values)))
        return {"k": raw[-1], "d": calculate("mean", tuple(raw))}
    if name == "stochastic":
        signal = int(parameters["signal"])
        if len(bars) < period + signal - 1:
            raise WarmUp("stochastic signal window is incomplete")
        values = tuple(
            _stochastic(bars[end - period : end])
            for end in range(len(bars) - signal + 1, len(bars) + 1)
        )
        return {"k": values[-1], "d": calculate("mean", values)}
    if name == "williams_r":
        return {"value": _stochastic(bars[-period:]) - 100}
    if name == "cci":
        typicals = tuple(typical(bar) for bar in bars[-period:])
        mean = sum(typicals, Fraction(0)) / period
        deviation = sum((abs(value - mean) for value in typicals), Fraction(0)) / period
        if not deviation:
            raise ValueError("CCI requires nonzero dispersion")
        return {"value": _decimal_ratio((typicals[-1] - mean) / (Fraction("0.015") * deviation))}
    if name == "trix":
        triple = smooth(smooth(smooth(closes, period), period), period)
        if len(triple) < 2:
            raise WarmUp("TRIX needs two triple-smoothed values")
        return {"value": _scaled(triple[-1] - triple[-2], triple[-2])}
    if len(bars) <= period:
        raise WarmUp("prior observation is required")
    if name == "mfi":
        return {"value": _money_flow(bars[-(period + 1) :])}
    previous = closes[-(period + 1)]
    change = closes[-1] - previous
    return {"value": change if name == "momentum" else _scaled(change, previous)}
