"""Causal aggregation of qualified candles over UTC calendar windows."""

from collections.abc import Iterable
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from fractions import Fraction
from typing import Literal

from pydantic import BaseModel, ConfigDict, TypeAdapter

from quantcore.domain.futures import candle_end
from quantcore.domain.ohlcv import NonnegativeVolume, PositivePrice, UTCTimestamp
from quantcore.quantitative.indicator_types import IndicatorBar
from quantcore.quantitative.metrics import _decimal

type Timeframe = Literal[
    "1s", "5s", "15s", "1m", "3m", "5m", "15m", "30m", "1h", "4h", "1d", "1w", "1M"
]
_SECONDS: dict[Timeframe, int] = {
    "1s": 1,
    "5s": 5,
    "15s": 15,
    "1m": 60,
    "3m": 180,
    "5m": 300,
    "15m": 900,
    "30m": 1800,
    "1h": 3600,
    "4h": 14400,
    "1d": 86400,
    "1w": 604800,
}
_EPOCH = datetime(1970, 1, 1, tzinfo=UTC)
_MONDAY = datetime(1970, 1, 5, tzinfo=UTC)
_STAMP = TypeAdapter[datetime](UTCTimestamp)


class CandleWindow(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid", strict=True)
    timeframe: Timeframe
    open_at: UTCTimestamp
    end_at: UTCTimestamp


class CandleValues(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid", strict=True)
    open: PositivePrice
    high: PositivePrice
    low: PositivePrice
    close: PositivePrice
    base_volume: NonnegativeVolume
    quote_volume: NonnegativeVolume | None


class CandleAggregation(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid", strict=True)
    window: CandleWindow
    source_timeframe: Timeframe
    as_of: UTCTimestamp
    kind: Literal["native", "derived"]
    quality: Literal["valid", "gap", "conflict", "unavailable"]
    expected_count: int
    valid_count: int = 0
    available_at: UTCTimestamp | None = None
    references: tuple[str, ...] = ()
    bar: CandleValues | None = None


def _step(timeframe: Timeframe) -> timedelta:
    try:
        return timedelta(seconds=_SECONDS[timeframe])
    except KeyError as exc:
        raise ValueError("unsupported candle timeframe") from exc


def candle_window(timeframe: Timeframe, at: datetime) -> CandleWindow:
    """Find the half-open UTC bucket containing an instant, with weeks starting Monday."""
    stamp = _STAMP.validate_python(at)
    if timeframe == "1M":
        start = stamp.replace(day=1, hour=0, minute=0, second=0, microsecond=0)
        end = candle_end(start, timeframe)
    else:
        anchor = _MONDAY if timeframe == "1w" else _EPOCH
        step = _step(timeframe)
        start = anchor + (stamp - anchor) // step * step
        end = start + step
    return CandleWindow(timeframe=timeframe, open_at=start, end_at=end)


def _expected_count(source: Timeframe, target: CandleWindow) -> int:
    if source == target.timeframe:
        return 1
    if source == "1M" or (source == "1w" and target.timeframe == "1M"):
        raise ValueError("source timeframe cannot tile the target calendar")
    step = _step(source)
    count, remainder = divmod(target.end_at - target.open_at, step)
    if count == 0 or remainder or candle_window(source, target.open_at).open_at != target.open_at:
        raise ValueError("source timeframe cannot tile the target window")
    return count


def _values_key(bar: IndicatorBar) -> tuple[Decimal | None, ...]:
    return bar.open, bar.high, bar.low, bar.close, bar.base_volume, bar.quote_volume


def _exact_volume(values: Iterable[Decimal]) -> Decimal:
    return _decimal(sum(map(Fraction, values), Fraction()))


def aggregate_candles(
    bars: Iterable[IndicatorBar],
    *,
    source_timeframe: Timeframe,
    timeframe: Timeframe,
    open_at: datetime,
    as_of: datetime,
) -> CandleAggregation:
    """Aggregate one target window from a single stream of final, durable candles.

    The caller isolates the stream and resolves historical revisions as of the cutoff.
    Independently visible, contradictory values for the same source slot fail closed.
    """
    cutoff = _STAMP.validate_python(as_of)
    opening = _STAMP.validate_python(open_at)
    window = candle_window(timeframe, opening)
    if window.open_at != opening:
        raise ValueError("target opening must be aligned to the UTC calendar")
    expected = _expected_count(source_timeframe, window)
    kind: Literal["native", "derived"] = (
        "native" if source_timeframe == window.timeframe else "derived"
    )
    if window.end_at > cutoff:
        return CandleAggregation(
            window=window,
            source_timeframe=source_timeframe,
            as_of=cutoff,
            kind=kind,
            quality="unavailable",
            expected_count=expected,
        )

    slots: dict[datetime, list[IndicatorBar]] = {}
    for bar in bars:
        if bar.available_at > cutoff or not opening <= bar.open_at < window.end_at:
            continue
        source_window = candle_window(source_timeframe, bar.open_at)
        if (bar.open_at, bar.end_at) != (source_window.open_at, source_window.end_at):
            raise ValueError("source candle window must match its UTC calendar alignment")
        slots.setdefault(bar.open_at, []).append(bar)

    selected: list[IndicatorBar] = []
    references: list[str] = []
    conflict = False
    for opened in sorted(slots):
        rows = slots[opened]
        if len({_values_key(row) for row in rows}) != 1:
            conflict = True
            references.extend(sorted({row.reference for row in rows}))
            continue
        first = min(rows, key=lambda row: (row.available_at, row.reference))
        selected.append(first)
        references.append(first.reference)

    quality: Literal["valid", "gap", "conflict", "unavailable"]
    if conflict:
        quality = "conflict"
    elif len(selected) != expected:
        quality = "gap"
    else:
        quality = "valid"
    values = None
    availability = None
    if quality == "valid":
        quote = [row.quote_volume for row in selected if row.quote_volume is not None]
        values = CandleValues(
            open=selected[0].open,
            high=max(row.high for row in selected),
            low=min(row.low for row in selected),
            close=selected[-1].close,
            base_volume=_exact_volume(row.base_volume for row in selected),
            quote_volume=_exact_volume(quote) if len(quote) == len(selected) else None,
        )
        availability = max(row.available_at for row in selected)
    return CandleAggregation(
        window=window,
        source_timeframe=source_timeframe,
        as_of=cutoff,
        kind=kind,
        quality=quality,
        expected_count=expected,
        valid_count=len(selected),
        available_at=availability,
        references=tuple(references),
        bar=values,
    )
