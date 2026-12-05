"""Causal trend indicators on one complete segment of closed candles."""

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
from quantcore.quantitative.indicator_volatility import true_range

_ZERO = Decimal(0)
_ONE = Decimal(1)
type Bars = tuple[IndicatorBar, ...]

DEFINITIONS: dict[str, IndicatorDefinition] = {
    "adx": IndicatorDefinition(
        "HLC. Seed Wilder smoothed TR and directional moves with sums of n transitions. "
        "DM+/- selects the strictly larger positive high rise or low fall; ties contribute "
        "zero. DI+/- = 100 * smoothed DM+/- / smoothed TR. DX = 100 * |DI+ - DI-| / "
        "(DI+ + DI-). Seed ADX with n consecutive defined DX values, then Wilder smooth. "
        "First joint result after 2n candles. Zero TR or total DM makes DX undefined "
        "and restarts the ADX seed.",
        {"period": 14},
        {"adx": "percent", "plus_di": "percent", "minus_di": "percent"},
    ),
    "supertrend": IndicatorDefinition(
        "HLC. TR uses the previous close. Wilder ATR begins with "
        "the mean of n TR. Basic bands are (H+L)/2 +/- multiplier * ATR. The upper band "
        "can decrease and the lower band can increase; reset each when the previous close "
        "breaks it. Start at the upper band (-1) on candle n+1. A strict close through the "
        "active band changes direction; +1 uses the lower band.",
        {"period": 10, "multiplier": Decimal(3)},
        {"supertrend": "price", "direction": "direction"},
    ),
    "ichimoku": IndicatorDefinition(
        "HLC. Tenkan, Kijun and Senkou B are midpoints of the highest high and lowest low "
        "over their respective windows. Senkou A averages Tenkan and Kijun. Chikou source "
        "is the current close. All five outputs are timestamped at computation, including "
        "spans conventionally displayed +/-26 bars away. Warm-up is the longest window.",
        {"tenkan": 9, "kijun": 26, "senkou_b": 52},
        dict.fromkeys(("tenkan", "kijun", "senkou_a", "senkou_b", "chikou_source"), "price"),
    ),
    "parabolic_sar": IndicatorDefinition(
        "HL. Seed on candle two. Start down if the positive low fall exceeds the high rise, "
        "else up. Seed SAR and extreme from the two-bar low/high (reversed when down). "
        "Project SAR + acceleration * (extreme - SAR), clamped by the two preceding "
        "lows/highs. A touch reverses direction; SAR resets to the previous extreme "
        "extended to include the current range. On reversal acceleration resets to step. "
        "Each new extreme adds step up to maximum. Direction is +1 up or -1 down.",
        {"step": Decimal("0.02"), "maximum": Decimal("0.2")},
        {"sar": "price", "direction": "direction"},
    ),
    "aroon": IndicatorDefinition(
        "HL. Up/down = 100 * (n - age of highest high/lowest low) / n. Search n+1 "
        "candles including today, preferring the most recent equal extreme.",
        {"period": 14},
        {"up": "percent", "down": "percent"},
    ),
}


def _require(bars: Bars, count: int) -> None:
    if len(bars) < count:
        raise WarmUp(f"trend calculation requires {count} candles")


def _adx(bars: Bars, n: int) -> dict[str, Decimal]:
    _require(bars, 2 * n)
    tr = plus = minus = _ZERO
    seed_sum = adx = _ZERO
    count = 0
    for index, (previous, bar) in enumerate(pairwise(bars), start=1):
        rise, fall = bar.high - previous.high, previous.low - bar.low
        if index > n:
            tr -= tr / n
            plus -= plus / n
            minus -= minus / n
        tr += true_range(previous, bar)
        plus += rise if rise > 0 and rise > fall else _ZERO
        minus += fall if fall > 0 and fall > rise else _ZERO
        if index < n:
            continue
        if tr == 0 or plus + minus == 0:
            count = 0
            seed_sum = _ZERO
            continue
        dx = 100 * abs(plus - minus) / (plus + minus)
        if count < n:
            count += 1
            seed_sum += dx
            if count == n:
                adx = seed_sum / n
        else:
            adx = (adx * (n - 1) + dx) / n
    if count < n:
        raise ValueError("ADX requires a seed of consecutive defined DX values")
    return {"adx": adx, "plus_di": 100 * plus / tr, "minus_di": 100 * minus / tr}


def _supertrend(bars: Bars, n: int, multiplier: Decimal) -> dict[str, Decimal]:
    if multiplier <= 0:
        raise ValueError("Supertrend multiplier must be positive")
    _require(bars, n + 1)
    ranges = tuple(true_range(previous, current) for previous, current in pairwise(bars))
    atr_values = smooth(ranges, n, wilder=True)
    atr = atr_values[0]
    midpoint = (bars[n].high + bars[n].low) / 2
    upper, lower = midpoint + multiplier * atr, midpoint - multiplier * atr
    rising = False
    for i, atr in enumerate(atr_values[1:], start=n + 1):
        bar, previous_close = bars[i], bars[i - 1].close
        midpoint = (bar.high + bar.low) / 2
        basic_upper, basic_lower = midpoint + multiplier * atr, midpoint - multiplier * atr
        upper = basic_upper if previous_close > upper else min(basic_upper, upper)
        lower = basic_lower if previous_close < lower else max(basic_lower, lower)
        rising = bar.close >= lower if rising else bar.close > upper
    return {"supertrend": lower if rising else upper, "direction": _ONE if rising else -_ONE}


def _ichimoku(bars: Bars, params: Mapping[str, Parameter]) -> dict[str, Decimal]:
    windows = {key: int(params[key]) for key in ("tenkan", "kijun", "senkou_b")}
    _require(bars, max(windows.values()))
    values = {}
    for key, length in windows.items():
        window = bars[-length:]
        values[key] = (max(bar.high for bar in window) + min(bar.low for bar in window)) / 2
    values["senkou_a"] = (values["tenkan"] + values["kijun"]) / 2
    values["chikou_source"] = bars[-1].close
    return values


def _sar(bars: Bars, step: Decimal, maximum: Decimal) -> dict[str, Decimal]:
    if not 0 < step <= maximum <= 1:
        raise ValueError("Parabolic SAR requires 0 < step <= maximum <= 1")
    _require(bars, 2)
    first, second = bars[:2]
    rising = first.low - second.low <= max(_ZERO, second.high - first.high)
    low, high = min(first.low, second.low), max(first.high, second.high)
    sar, extreme = (low, high) if rising else (high, low)
    acceleration = step
    for i in range(2, len(bars)):
        bar = bars[i]
        projected = sar + acceleration * (extreme - sar)
        if rising:
            sar = min(projected, bars[i - 1].low, bars[i - 2].low)
            if bar.low <= sar:
                rising, sar, extreme, acceleration = False, max(extreme, bar.high), bar.low, step
            elif bar.high > extreme:
                extreme, acceleration = bar.high, min(maximum, acceleration + step)
        else:
            sar = max(projected, bars[i - 1].high, bars[i - 2].high)
            if bar.high >= sar:
                rising, sar, extreme, acceleration = True, min(extreme, bar.low), bar.high, step
            elif bar.low < extreme:
                extreme, acceleration = bar.low, min(maximum, acceleration + step)
    return {"sar": sar, "direction": _ONE if rising else -_ONE}


def _aroon(bars: Bars, n: int) -> dict[str, Decimal]:
    _require(bars, n + 1)
    window = bars[-(n + 1) :]
    # Scan backwards so the first equal extreme is the most recent.
    descending = range(n, -1, -1)
    high_at = max(descending, key=lambda i: window[i].high)
    low_at = min(descending, key=lambda i: window[i].low)
    return {"up": Decimal(100 * high_at) / n, "down": Decimal(100 * low_at) / n}


def compute(name: str, bars: Bars, parameters: Mapping[str, Parameter]) -> dict[str, Decimal]:
    if name not in DEFINITIONS:
        raise KeyError(name)
    if any(isinstance(value, int) and value < 1 for value in parameters.values()):
        raise ValueError("trend periods must be positive")
    if name == "ichimoku":
        return _ichimoku(bars, parameters)
    if name == "parabolic_sar":
        return _sar(bars, Decimal(parameters["step"]), Decimal(parameters["maximum"]))
    period = int(parameters["period"])
    if name == "adx":
        return _adx(bars, period)
    if name == "supertrend":
        return _supertrend(bars, period, Decimal(parameters["multiplier"]))
    return _aroon(bars, period)
