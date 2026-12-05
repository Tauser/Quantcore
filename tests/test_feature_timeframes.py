"""Synthetic tests of UTC candle alignment, coverage and cutoff behavior."""

from datetime import UTC, datetime, timedelta, timezone
from decimal import Decimal

import pytest

from quantcore.quantitative.feature_timeframes import (
    Timeframe,
    aggregate_candles,
    candle_window,
)
from quantcore.quantitative.indicator_types import IndicatorBar

pytestmark = pytest.mark.synthetic
_START = datetime(2024, 2, 1, tzinfo=UTC)


def _bar(
    opened: datetime,
    step: timedelta,
    *,
    reference: str,
    delay: timedelta = timedelta(0),
    open: Decimal = Decimal("2"),
    high: Decimal = Decimal("3"),
    low: Decimal = Decimal("1"),
    close: Decimal = Decimal("2"),
    volume: Decimal = Decimal("1"),
    quote: Decimal | None = Decimal("2"),
) -> IndicatorBar:
    return IndicatorBar(
        open_at=opened,
        end_at=opened + step,
        available_at=opened + step + delay,
        open=open,
        high=high,
        low=low,
        close=close,
        base_volume=volume,
        quote_volume=quote,
        reference=reference,
    )


@pytest.mark.parametrize(
    ("frame", "instant", "opened", "ended"),
    [
        ("15s", "2024-02-01T00:00:29.000001Z", "2024-02-01T00:00:15Z", "2024-02-01T00:00:30Z"),
        ("4h", "2024-02-01T05:30:00-03:00", "2024-02-01T08:00:00Z", "2024-02-01T12:00:00Z"),
        ("1w", "2023-01-01T23:59:59Z", "2022-12-26T00:00:00Z", "2023-01-02T00:00:00Z"),
        ("1w", "2023-01-02T00:00:00Z", "2023-01-02T00:00:00Z", "2023-01-09T00:00:00Z"),
        ("1M", "2024-02-29T23:59:59Z", "2024-02-01T00:00:00Z", "2024-03-01T00:00:00Z"),
        ("1M", "2023-12-31T23:59:59Z", "2023-12-01T00:00:00Z", "2024-01-01T00:00:00Z"),
    ],
)
def test_utc_windows(frame: Timeframe, instant: str, opened: str, ended: str) -> None:
    window = candle_window(frame, datetime.fromisoformat(instant))
    assert window.timeframe == frame
    assert window.open_at == datetime.fromisoformat(opened)
    assert window.end_at == datetime.fromisoformat(ended)
    assert window.open_at.tzinfo is UTC


def test_aggregation_is_exact_and_uses_earliest_committed_equivalent_evidence() -> None:
    step = timedelta(seconds=5)
    first = _bar(_START, step, reference="first", volume=Decimal("1E+40"))
    last = _bar(
        _START + 2 * step,
        step,
        reference="last",
        low=Decimal("0.5"),
        close=Decimal("2.5"),
        quote=None,
        volume=Decimal("1E-40"),
    )
    middle = _bar(
        _START + step,
        step,
        reference="middle",
        high=Decimal("4"),
        volume=Decimal("0"),
        delay=2 * step,
    )
    duplicate = middle.model_copy(
        update={"reference": "duplicate", "available_at": middle.available_at + step}
    )
    result = aggregate_candles(
        [last, duplicate, first, middle],
        source_timeframe="5s",
        timeframe="15s",
        open_at=_START.astimezone(timezone(timedelta(hours=-3))),
        as_of=duplicate.available_at,
    )
    assert result.kind == "derived"
    assert result.quality == "valid"
    assert result.valid_count == result.expected_count == 3
    assert result.available_at == middle.available_at
    assert result.references == ("first", "middle", "last")
    assert result.bar is not None
    assert (result.bar.open, result.bar.high, result.bar.low, result.bar.close) == (
        Decimal("2"),
        Decimal("4"),
        Decimal("0.5"),
        Decimal("2.5"),
    )
    assert result.bar.base_volume == Decimal("1" + "0" * 40 + "." + "0" * 39 + "1")
    assert result.bar.quote_volume is None
    assert isinstance(result.bar.model_dump(mode="json")["base_volume"], str)


def test_partial_target_and_uncommitted_components_never_expose_values() -> None:
    step = timedelta(minutes=1)
    first = _bar(_START, step, reference="first")
    middle = _bar(_START + step, step, reference="middle")
    last = _bar(_START + 2 * step, step, reference="last", delay=step)
    rows = [first, middle, last]

    unclosed = aggregate_candles(
        rows, source_timeframe="1m", timeframe="3m", open_at=_START, as_of=middle.end_at
    )
    assert unclosed.quality == "unavailable"
    assert unclosed.bar is None
    assert unclosed.references == ()
    assert unclosed.valid_count == 0

    gap = aggregate_candles(
        rows, source_timeframe="1m", timeframe="3m", open_at=_START, as_of=last.end_at
    )
    assert gap.quality == "gap"
    assert gap.bar is None and gap.available_at is None
    assert gap.references == ("first", "middle")
    assert gap.valid_count == 2

    valid = aggregate_candles(
        rows, source_timeframe="1m", timeframe="3m", open_at=_START, as_of=last.available_at
    )
    assert valid.quality == "valid"
    assert valid.available_at == last.available_at
    assert valid.bar is not None
    assert valid.bar.quote_volume == Decimal("6")


def test_native_conflict_only_changes_quality_when_the_second_value_is_visible() -> None:
    step = timedelta(days=29)
    first = _bar(_START, step, reference="initial")
    conflicting = _bar(_START, step, reference="later", volume=Decimal("2"), delay=step)
    rows = [conflicting, first]
    valid = aggregate_candles(
        rows, source_timeframe="1M", timeframe="1M", open_at=_START, as_of=first.available_at
    )
    assert valid.kind == "native"
    assert valid.quality == "valid"
    assert valid.references == ("initial",)
    rejected = aggregate_candles(
        rows, source_timeframe="1M", timeframe="1M", open_at=_START, as_of=conflicting.available_at
    )
    assert rejected.quality == "conflict"
    assert rejected.bar is None
    assert rejected.references == ("initial", "later")
    assert rejected.valid_count == 0


def test_month_counts_actual_calendar_days_and_rejects_unsupported_tiles() -> None:
    daily = timedelta(days=1)
    end = _START + 29 * daily
    rows = [_bar(_START + index * daily, daily, reference=str(index)) for index in range(30)]
    result = aggregate_candles(
        rows, source_timeframe="1d", timeframe="1M", open_at=_START, as_of=end + daily
    )
    assert result.quality == "valid"
    assert result.valid_count == 29
    assert result.window.end_at == end
    assert result.available_at == end
    assert result.references[-1] == "28"
    assert result.bar is not None
    assert result.bar.base_volume == Decimal("29")

    for source, target in (("1w", "1M"), ("1M", "1d"), ("1h", "15m"), ("3m", "5m")):
        with pytest.raises(ValueError, match="tile"):
            aggregate_candles(
                (), source_timeframe=source, timeframe=target, open_at=_START, as_of=end
            )


def test_misaligned_and_wrong_duration_windows_are_rejected() -> None:
    minute = timedelta(minutes=1)
    with pytest.raises(ValueError, match="target opening"):
        aggregate_candles(
            (), source_timeframe="1m", timeframe="5m", open_at=_START + minute, as_of=_START
        )
    invalid = _bar(_START + minute, 2 * minute, reference="invalid")
    with pytest.raises(ValueError, match="source candle window"):
        aggregate_candles(
            (invalid,),
            source_timeframe="1m",
            timeframe="5m",
            open_at=_START,
            as_of=_START + 5 * minute,
        )
