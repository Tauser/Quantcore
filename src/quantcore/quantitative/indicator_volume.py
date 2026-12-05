"""Volume indicators on closed candles with explicit VWAP provenance."""

from collections.abc import Mapping
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from fractions import Fraction
from itertools import accumulate, pairwise

from quantcore.quantitative.indicator_averages import smooth
from quantcore.quantitative.indicator_momentum import typical
from quantcore.quantitative.indicator_types import (
    IndicatorBar,
    IndicatorDefinition,
    MissingInput,
    Parameter,
    WarmUp,
)
from quantcore.quantitative.metrics import calculate

ZERO = Decimal(0)
_BASE = {"value": "base"}
_RATIO = {"value": "ratio"}
_PRICE = {"value": "price"}
_EPOCH = datetime(1970, 1, 1, tzinfo=UTC)
DEFINITIONS = {
    "obv": IndicatorDefinition("Signed base volume by close change; starts at zero.", {}, _BASE),
    "volume_sma": IndicatorDefinition("SMA of base volume.", {"period": 20}, _BASE),
    "volume_ema": IndicatorDefinition("SMA-seeded EMA of base volume.", {"period": 20}, _BASE),
    "rvol": IndicatorDefinition(
        "Latest base volume / average of preceding period.", {"period": 20}, _RATIO
    ),
    "rolling_vwap": IndicatorDefinition(
        "Quote turnover over base volume; optional HLC3 candle approximation.",
        {"period": 20, "approximate": 0},
        _PRICE,
    ),
    "session_vwap": IndicatorDefinition(
        "Turnover/base volume since 00:00 UTC; optional HLC3 candle approximation.",
        {"approximate": 0},
        _PRICE,
    ),
    "anchored_vwap": IndicatorDefinition(
        "Turnover/base volume from explicit UTC Unix-seconds anchor; optional HLC3 proxy.",
        {"anchor_epoch_seconds": 0, "approximate": 0},
        _PRICE,
    ),
    "cmf": IndicatorDefinition(
        "Window sum of money-flow volume divided by window base volume.",
        {"period": 20},
        _RATIO,
    ),
    "ad_line": IndicatorDefinition(
        "Cumulative money-flow volume; flat bars contribute zero.", {}, _BASE
    ),
    "chaikin_oscillator": IndicatorDefinition(
        "Fast minus slow SMA-seeded EMA of the accumulation/distribution line.",
        {"fast": 3, "slow": 10},
        _BASE,
    ),
    "vpt": IndicatorDefinition(
        "Cumulative base volume times fractional close return; zero seed.", {}, _BASE
    ),
}


def _ratio(numerator: Decimal, denominator: Decimal) -> Decimal:
    if not denominator:
        raise ValueError("volume denominator is zero")
    return numerator / denominator


def _flow(bar: IndicatorBar) -> Decimal:
    span = bar.high - bar.low
    if not span:
        return ZERO
    return bar.base_volume * ((bar.close - bar.low) - (bar.high - bar.close)) / span


def _window(bars: tuple[IndicatorBar, ...], period: int) -> tuple[IndicatorBar, ...]:
    if len(bars) < period:
        raise WarmUp("volume window is incomplete")
    return bars[-period:]


def _vwap(
    name: str, bars: tuple[IndicatorBar, ...], parameters: Mapping[str, Parameter]
) -> Decimal:
    mode = parameters["approximate"]
    if mode not in (0, 1):
        raise ValueError("approximation indicator must be 0 or 1")
    if name == "rolling_vwap":
        eligible = _window(bars, int(parameters["period"]))
    else:
        session = bars[-1].open_at.replace(hour=0, minute=0, second=0, microsecond=0)
        if name == "session_vwap":
            if bars[-1].end_at - session > timedelta(days=1):
                raise MissingInput("candle straddles the UTC session boundary")
            anchor = session
        else:
            try:
                anchor = _EPOCH + timedelta(seconds=int(parameters["anchor_epoch_seconds"]))
            except OverflowError as exc:
                raise ValueError("anchor is outside the supported calendar") from exc
        eligible = tuple(bar for bar in bars if bar.open_at >= anchor)
        if not eligible or eligible[0].open_at != anchor:
            raise MissingInput("VWAP anchor is absent from the contiguous segment")
    quote = base = Fraction(0)
    for bar in eligible:
        volume = Fraction(bar.base_volume)
        if mode:
            turnover = typical(bar) * volume
        else:
            if bar.quote_volume is None:
                raise MissingInput("quote turnover is required for the exact candle aggregate")
            turnover = Fraction(bar.quote_volume)
            if not Fraction(bar.low) * volume <= turnover <= Fraction(bar.high) * volume:
                raise MissingInput("published turnover is incompatible with the candle range")
        quote += turnover
        base += volume
    if not base:
        raise ValueError("volume denominator is zero")
    result = quote / base
    return Decimal(result.numerator) / Decimal(result.denominator)


def compute(
    name: str, bars: tuple[IndicatorBar, ...], parameters: Mapping[str, Parameter]
) -> dict[str, Decimal]:
    if name.endswith("_vwap"):
        return {"value": _vwap(name, bars, parameters)}
    if name == "obv":
        return {
            "value": sum(
                (
                    right.base_volume * ((right.close > left.close) - (right.close < left.close))
                    for left, right in pairwise(bars)
                ),
                ZERO,
            )
        }
    if name == "vpt":
        return {
            "value": sum(
                (
                    right.base_volume * (right.close - left.close) / left.close
                    for left, right in pairwise(bars)
                ),
                ZERO,
            )
        }
    if name == "ad_line":
        return {"value": sum((_flow(bar) for bar in bars), ZERO)}
    if name == "chaikin_oscillator":
        fast, slow = int(parameters["fast"]), int(parameters["slow"])
        if fast >= slow:
            raise ValueError("Chaikin requires fast < slow")
        line = tuple(accumulate(_flow(bar) for bar in bars))
        return {"value": smooth(line, fast)[-1] - smooth(line, slow)[-1]}
    period = int(parameters["period"])
    if name == "cmf":
        window = _window(bars, period)
        return {
            "value": _ratio(
                sum((_flow(bar) for bar in window), ZERO),
                sum((bar.base_volume for bar in window), ZERO),
            )
        }
    volumes = tuple(bar.base_volume for bar in bars)
    if name == "volume_ema":
        return {"value": smooth(volumes, period)[-1]}
    if name == "rvol":
        _window(bars, period + 1)
        return {"value": _ratio(volumes[-1], calculate("mean", volumes[-period - 1 : -1]))}
    return {"value": calculate("mean", tuple(bar.base_volume for bar in _window(bars, period)))}
