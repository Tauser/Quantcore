"""F3.5 sessions, calendars and events: DST, coverage, versions and incomplete windows.

Candles here are synthetic and only validate contracts. Calendar dates come from the
official versions in ``market_calendars_data`` (verified against the source pages).
"""

import re
from datetime import UTC, date, datetime, time, timedelta
from decimal import Decimal as D

import pytest
from pydantic import ValidationError

from quantcore.intelligence.anomaly_controls import session_of
from quantcore.intelligence.market_calendar import (
    CalendarRegistry,
    CalendarSource,
    Closure,
    CoverageError,
    EarlyClose,
    EventObservation,
    ExchangeCalendar,
    Phase,
    current_events,
    latest_versions,
    market_status,
    overlapping_events,
    revision,
    scheduled_events,
    trading_sessions,
    view_event,
)
from quantcore.intelligence.market_calendars_data import NYSE, TSE, official_registry
from quantcore.intelligence.segment import Segment, visible_segment
from quantcore.intelligence.session_calendar import (
    LOCAL_BUSINESS_HOURS,
    UTC_BLOCKS,
    SessionConvention,
    SessionWindow,
    crypto_boundaries,
    crypto_period,
    iana_zone,
    local_instant,
    segments,
    session_label,
    sessions_at,
    tzdata_version,
    window_intervals,
)
from quantcore.intelligence.session_metrics import (
    SessionActivityConfig,
    classify_session_activity,
    event_windows,
    seasonality,
    summarize_by_label,
    window_stats,
)
from quantcore.quantitative.contracts import SeriesId
from quantcore.quantitative.indicator_types import IndicatorBar

pytestmark = pytest.mark.synthetic

HOUR = timedelta(hours=1)
SERIES = SeriesId(
    venue="synthetic",
    market="spot",
    instrument="BTC/USDT",
    source="fixture",
    dataset="ohlcv-1h",
    version="1",
    unit="USDT",
)


def utc(*args: int) -> datetime:
    return datetime(*args, tzinfo=UTC)


def bar(
    open_at: datetime,
    *,
    step: timedelta = HOUR,
    close: str = "100",
    volume: str = "10",
    open_: str = "100",
    delay: timedelta = timedelta(0),
) -> IndicatorBar:
    high = max(D(open_), D(close)) + 1
    low = min(D(open_), D(close)) - 1
    return IndicatorBar(
        open_at=open_at,
        end_at=open_at + step,
        available_at=open_at + step + delay,
        open=D(open_),
        high=high,
        low=low,
        close=D(close),
        base_volume=D(volume),
        reference=f"fixture:{open_at.isoformat()}",
    )


def hourly(start: datetime, hours: int, volume: str = "10") -> list[IndicatorBar]:
    bars, price = [], D(100)
    for index in range(hours):
        # Alternating +1%/-1% keeps the realized variance per hour constant.
        close = price * (D("1.01") if index % 2 == 0 else D(1) / D("1.01"))
        bars.append(bar(start + HOUR * index, open_=str(price), close=str(close), volume=volume))
        price = close
    return bars


# --- time zones and conventions -------------------------------------------------


def test_zones_come_from_pinned_tzdata() -> None:
    assert re.fullmatch(r"20\d\d[a-z]", tzdata_version())
    assert iana_zone("UTC").key == "Etc/UTC"
    for key in ("Mars/Olympus", "../etc/passwd", "America//New_York"):
        with pytest.raises(ValueError):
            iana_zone(key)


def test_local_instant_rejects_dst_gap_and_fold() -> None:
    assert local_instant(date(2026, 3, 8), time(3, 30), "America/New_York") == utc(
        2026, 3, 8, 7, 30
    )
    with pytest.raises(ValueError, match="does not exist"):
        local_instant(date(2026, 3, 8), time(2, 30), "America/New_York")
    with pytest.raises(ValueError, match="ambiguous"):
        local_instant(date(2026, 11, 1), time(1, 30), "America/New_York")


@pytest.mark.parametrize(
    ("day", "london_open", "ny_open", "overlap_hours"),
    [
        (date(2026, 1, 15), 8, 13, 4),  # both on standard time
        (date(2026, 3, 16), 8, 12, 5),  # US already on DST, UK not yet
        (date(2026, 7, 15), 7, 12, 4),  # both on DST
        (date(2026, 10, 27), 8, 12, 5),  # UK back on GMT, US still on DST
        (date(2026, 11, 2), 8, 13, 4),
    ],
)
def test_business_hours_follow_each_zone_dst(
    day: date, london_open: int, ny_open: int, overlap_hours: int
) -> None:
    start = datetime.combine(day, time(0), tzinfo=UTC)
    found = {
        w.name: w
        for w in window_intervals(LOCAL_BUSINESS_HOURS, start, start + 24 * HOUR)
        if w.local_date == day
    }
    assert found["europe"].start.hour == london_open
    assert found["us"].start.hour == ny_open
    assert found["asia"].start == start  # Tokyo has no DST: 09:00 JST is 00:00 UTC
    pieces = segments(LOCAL_BUSINESS_HOURS, start, start + 24 * HOUR)
    overlap = [p for p in pieces if p.name == "europe+us"]
    assert sum((p.end - p.start for p in overlap), timedelta(0)) == overlap_hours * HOUR


def test_segments_partition_and_label_overlaps() -> None:
    start = utc(2026, 1, 15)
    pieces = segments(LOCAL_BUSINESS_HOURS, start, start + 24 * HOUR)
    assert pieces[0].start == start and pieces[-1].end == start + 24 * HOUR
    assert all(
        a.end == b.start and a.name != b.name for a, b in zip(pieces, pieces[1:], strict=False)
    )
    assert [p.name for p in pieces] == ["asia", "europe", "europe+us", "us", "off"]
    assert session_label(LOCAL_BUSINESS_HOURS, utc(2026, 1, 15, 14)) == "europe+us"
    assert sessions_at(LOCAL_BUSINESS_HOURS, utc(2026, 1, 15, 23)) == ()
    assert session_label(LOCAL_BUSINESS_HOURS, utc(2026, 1, 15, 23)) == "off"


def test_utc_blocks_reproduce_f34_session_of() -> None:
    start = utc(2026, 7, 1)
    for hour in range(24):
        moment = start + hour * HOUR + timedelta(minutes=30)
        assert session_label(UTC_BLOCKS, moment) == session_of(moment)


def test_conventions_are_never_official() -> None:
    assert not LOCAL_BUSINESS_HOURS.official and not UTC_BLOCKS.official
    window = SessionWindow(name="x", zone="UTC", start=time(1), end=time(2))
    with pytest.raises(ValidationError):
        SessionConvention(name="n", version="1", windows=(window,), statement="s", official=True)
    with pytest.raises(ValidationError):
        SessionConvention(name="n", version="1", windows=(window, window), statement="s")
    with pytest.raises(ValidationError):
        SessionWindow(name="x", zone="UTC", start=time(5), end=time(4))
    with pytest.raises(ValidationError):
        SessionWindow(name="x", zone="Nowhere/City", start=time(1), end=time(2))


def test_crypto_period_boundaries_are_utc() -> None:
    moment = utc(2026, 12, 31, 23, 59)
    assert crypto_period(moment, "day") == (utc(2026, 12, 31), utc(2027, 1, 1))
    assert crypto_period(moment, "week") == (utc(2026, 12, 28), utc(2027, 1, 4))
    assert crypto_period(moment, "month") == (utc(2026, 12, 1), utc(2027, 1, 1))
    assert crypto_period(utc(2028, 2, 29, 12), "month") == (utc(2028, 2, 1), utc(2028, 3, 1))
    local = datetime(2026, 1, 1, 1, tzinfo=iana_zone("Asia/Tokyo"))  # 2025-12-31 16:00 UTC
    assert crypto_period(local, "day")[0] == utc(2025, 12, 31)
    weeks = list(crypto_boundaries(utc(2026, 11, 1), utc(2026, 11, 30), "week"))
    assert weeks == [
        utc(2026, 11, 2),
        utc(2026, 11, 9),
        utc(2026, 11, 16),
        utc(2026, 11, 23),
        utc(2026, 11, 30),
    ]
    assert all(w.weekday() == 0 for w in weeks)


# --- official calendars ---------------------------------------------------------

_DAYS = ("Monday", "Tuesday", "Wednesday", "Thursday", "Friday", "Saturday", "Sunday")


def test_source_wording_matches_each_listed_date() -> None:
    for item in NYSE.closures:
        assert item.source_text.startswith(_DAYS[item.day.weekday()])
        assert item.source_text.endswith(f" {item.day.day}")
    for early in NYSE.early_closes:
        assert early.source_text.startswith(_DAYS[early.day.weekday()])
        assert early.source_text.endswith(f"{early.day.day}, {early.day.year}")
    for item in TSE.closures:
        assert item.source_text.endswith(f"({_DAYS[item.day.weekday()][:3]}.)")
        assert f" {item.day.day} (" in item.source_text


def test_nyse_sessions_follow_dst_holidays_and_early_closes() -> None:
    sessions = {
        s.local_date: s for s in trading_sessions(NYSE, date(2026, 10, 30), date(2026, 11, 30))
    }
    assert sessions[date(2026, 10, 30)].open_at == utc(2026, 10, 30, 13, 30)  # EDT
    assert sessions[date(2026, 11, 2)].open_at == utc(2026, 11, 2, 14, 30)  # EST
    assert date(2026, 11, 26) not in sessions  # Thanksgiving
    assert date(2026, 11, 1) not in sessions  # Sunday
    friday = sessions[date(2026, 11, 27)]
    assert friday.early_close and friday.close_at == utc(2026, 11, 27, 18)
    assert market_status(NYSE, utc(2026, 11, 27, 18, 30)) == "closed"
    assert market_status(NYSE, utc(2026, 11, 27, 17, 59)) == "open"
    assert market_status(NYSE, utc(2026, 11, 26, 15)) == "closure"
    assert market_status(NYSE, utc(2026, 11, 28, 15)) == "weekend"
    assert market_status(NYSE, utc(2025, 12, 31, 15)) == "uncovered"
    with pytest.raises(CoverageError):
        trading_sessions(NYSE, date(2025, 12, 31), date(2026, 1, 5))
    with pytest.raises(CoverageError):
        NYSE.day_status(date(2029, 1, 2))


def test_tse_has_two_phases_and_a_lunch_break() -> None:
    day = trading_sessions(TSE, date(2026, 11, 4), date(2026, 11, 4))
    assert [(s.phase, s.open_at, s.close_at) for s in day] == [
        ("morning", utc(2026, 11, 4, 0), utc(2026, 11, 4, 2, 30)),
        ("afternoon", utc(2026, 11, 4, 3, 30), utc(2026, 11, 4, 6, 30)),
    ]
    assert market_status(TSE, utc(2026, 11, 4, 3)) == "closed"
    assert market_status(TSE, utc(2026, 11, 3, 1)) == "closure"  # Culture Day
    assert market_status(TSE, utc(2026, 12, 31, 1)) == "closure"
    assert market_status(TSE, utc(2028, 1, 4, 1)) == "uncovered"


def _source(retrieved: datetime) -> CalendarSource:
    return CalendarSource(
        publisher="fixture", url="https://example.org/cal", retrieved_at=retrieved, covers="fixture"
    )


def _calendar(version: str, known: datetime, closures: tuple[date, ...] = ()) -> ExchangeCalendar:
    return ExchangeCalendar(
        exchange="XTST",
        zone="Europe/London",
        version=version,
        phases=(Phase(name="core", open=time(8), close=time(16)),),
        coverage_start=date(2026, 1, 1),
        coverage_end=date(2026, 12, 31),
        closures=tuple(Closure(day=d, name="h", source_text=str(d)) for d in closures),
        sources=(_source(known),),
        known_at=known,
    )


def test_calendar_validation_rejects_invented_or_inconsistent_days() -> None:
    known = utc(2026, 1, 1)
    with pytest.raises(ValidationError, match="outside"):
        _calendar("1", known, (date(2027, 1, 1),))
    with pytest.raises(ValidationError, match="known before"):
        ExchangeCalendar.model_validate(
            {**_calendar("1", known).model_dump(), "known_at": utc(2025, 12, 1)}
        )
    base = _calendar("1", known, (date(2026, 12, 25),)).model_dump()
    early = EarlyClose(day=date(2026, 12, 25), close=time(12, 30), source_text="x")
    with pytest.raises(ValidationError, match="not a trading day"):
        ExchangeCalendar.model_validate({**base, "early_closes": (early.model_dump(),)})
    late = EarlyClose(day=date(2026, 12, 24), close=time(17), source_text="x")
    with pytest.raises(ValidationError, match="inside the last phase"):
        ExchangeCalendar.model_validate({**base, "early_closes": (late.model_dump(),)})
    with pytest.raises(ValidationError, match="https"):
        CalendarSource(publisher="p", url="http://example.org", retrieved_at=known, covers="c")


def test_registry_hides_revisions_published_later() -> None:
    first = _calendar("1", utc(2026, 1, 10))
    second = _calendar("2", utc(2026, 6, 1), (date(2026, 9, 14),))
    registry = CalendarRegistry([second, first])
    assert registry.at("XTST", utc(2026, 1, 1)) is None
    assert registry.at("XTST", utc(2026, 5, 31)) == first
    assert registry.at("XTST", utc(2026, 6, 1)) == second
    assert registry.latest("XTST") == second
    change = revision(first, second)
    assert change.added_closures == (date(2026, 9, 14),) and not change.removed_closures
    with pytest.raises(ValueError):
        revision(second, first)
    with pytest.raises(ValueError, match="duplicate"):
        CalendarRegistry([first, _calendar("1", utc(2026, 2, 1))])
    # Before the revision is known the closure day still looks like a trading day.
    as_of = utc(2026, 5, 1)
    visible = registry.at("XTST", as_of)
    assert visible is not None and visible.day_status(date(2026, 9, 14)) == "trading"
    assert official_registry().exchanges() == ("XNYS", "XTKS")


def test_events_separate_scheduled_known_and_occurred() -> None:
    calendar = _calendar("1", utc(2026, 3, 1))
    (open_, close) = scheduled_events(calendar, date(2026, 3, 2), date(2026, 3, 2))
    assert open_.scheduled_at == utc(2026, 3, 2, 8) and close.kind == "phase_close"
    seen = EventObservation(
        event_id=open_.event_id,
        status="occurred",
        occurred_at=utc(2026, 3, 2, 8),
        observed_at=utc(2026, 3, 2, 8, 5),
        reference="fixture",
    )
    assert view_event(open_, [seen], utc(2026, 2, 1)).state == "not_known"
    assert view_event(open_, [seen], utc(2026, 3, 2, 7)).state == "scheduled"
    assert view_event(open_, [seen], utc(2026, 3, 2, 8, 1)).state == "due_unconfirmed"
    assert view_event(open_, [seen], utc(2026, 3, 2, 8, 5)).state == "occurred"
    cancelled = EventObservation(
        event_id=close.event_id,
        status="cancelled",
        occurred_at=None,
        observed_at=utc(2026, 3, 2, 12),
        reference="fixture",
    )
    assert view_event(close, [seen, cancelled], utc(2026, 3, 3)).state == "cancelled"
    with pytest.raises(ValidationError):
        EventObservation(
            event_id="e",
            status="occurred",
            occurred_at=None,
            observed_at=utc(2026, 1, 1),
            reference="r",
        )
    with pytest.raises(ValidationError):
        EventObservation(
            event_id="e",
            status="occurred",
            occurred_at=utc(2026, 1, 2),
            observed_at=utc(2026, 1, 1),
            reference="r",
        )


def test_overlapping_events_across_exchanges() -> None:
    nyse = scheduled_events(NYSE, date(2026, 11, 27), date(2026, 11, 27))
    tse = scheduled_events(TSE, date(2026, 11, 27), date(2026, 11, 27))
    pairs = overlapping_events((*nyse, *tse), timedelta(minutes=30), timedelta(hours=1))
    # TSE morning close (02:30 UTC) and afternoon open (03:30 UTC) windows intersect.
    assert ("XTKS:2026-11-27:morning:phase_close", "XTKS:2026-11-27:afternoon:phase_open") in pairs
    assert not any(a.startswith("XNYS") and b.startswith("XNYS") for a, b in pairs)
    with pytest.raises(ValueError):
        overlapping_events(nyse, timedelta(0), timedelta(0))


# --- descriptive statistics -----------------------------------------------------


def test_window_stats_are_exact_and_abstain_on_incomplete_windows() -> None:
    start = utc(2026, 1, 15)
    bars = [
        bar(start, close="110", volume="2"),
        bar(start + HOUR, open_="110", close="99", volume="3"),
    ]
    stats = window_stats(bars, HOUR, start, start + 2 * HOUR, start + 2 * HOUR)
    assert stats.quality == "valid"
    assert stats.simple_return == D("-0.01")
    assert stats.realized_variance == D("0.1") ** 2 + D("0.1") ** 2
    assert stats.base_volume == 5 and stats.volume_per_hour == D("2.5")
    assert stats.range_ratio == D(111) / D(98) - 1
    open_window = window_stats(bars, HOUR, start, start + 3 * HOUR, start + 2 * HOUR)
    assert open_window.quality == "insufficient" and open_window.simple_return is None
    gap = window_stats([bars[1]], HOUR, start, start + 2 * HOUR, start + 3 * HOUR)
    assert gap.quality == "gap" and gap.observed == 1
    late = [bars[0], bar(start + HOUR, delay=HOUR)]
    assert window_stats(late, HOUR, start, start + 2 * HOUR, start + 2 * HOUR).quality == (
        "insufficient"
    )
    summary = summarize_by_label([stats, open_window])
    assert summary[0].windows == 1 and summary[0].abstained == 1


def test_session_table_and_seasonality() -> None:
    start = utc(2026, 1, 12)
    bars = hourly(start, 48)
    pieces = segments(LOCAL_BUSINESS_HOURS, start, start + 48 * HOUR)
    stats = [window_stats(bars, HOUR, p.start, p.end, start + 48 * HOUR, p.name) for p in pieces]
    labels = {s.label: s for s in summarize_by_label(stats)}
    assert labels["europe+us"].windows == 2 and labels["off"].windows == 2
    assert labels["us"].mean_volume_per_hour == 10
    buckets = seasonality(bars, lambda b: b.open_at.hour, start + 47 * HOUR)
    assert len(buckets) == 24
    assert sum(b.candles for b in buckets) == 47  # the last candle is not visible yet


def test_event_windows_skip_unknown_events_and_name_overlaps() -> None:
    day = date(2026, 1, 15)
    calendar = _calendar("1", utc(2026, 1, 1))
    late = _calendar("2", utc(2026, 2, 1))
    events = (*scheduled_events(calendar, day, day), *scheduled_events(late, day, day))
    start = utc(2026, 1, 15)
    bars = hourly(start, 24)
    found = event_windows(bars, HOUR, events, HOUR, HOUR, start + 24 * HOUR)
    assert [w.event_id for w in found] == [
        "XTST:2026-01-15:core:phase_open",
        "XTST:2026-01-15:core:phase_close",
    ]
    half = window_stats(bars, HOUR, utc(2026, 1, 15, 16), utc(2026, 1, 15, 16, 30), start)
    assert half.quality == "domain"
    opening = found[0]
    assert opening.pre.quality == "valid" and opening.volume_ratio == 1
    assert opening.variance_ratio is not None and opening.overlapping == ()
    pending = event_windows(bars, HOUR, events, HOUR, HOUR, utc(2026, 1, 15, 8, 30))
    assert pending[0].post.quality == "insufficient"


def _segment(bars: list[IndicatorBar], as_of: datetime) -> Segment:
    return visible_segment(bars, SERIES, HOUR, as_of, required=1, stale_after=2)


def test_session_activity_compares_with_same_session_history() -> None:
    start = utc(2026, 1, 1)
    bars = hourly(start, 24 * 12)
    as_of = bars[-1].end_at
    typical = classify_session_activity(_segment(bars, as_of))
    assert typical.quality == "valid" and typical.state == "typical"
    assert typical.measurement("volume_ratio") == 1
    assert typical.measurement("session_hours") == 9
    # Triple the volume of the last complete US session (13:00-22:00 UTC in winter).
    last_us = (utc(2026, 1, 12, 13), utc(2026, 1, 12, 22))
    busy = [
        b.model_copy(update={"base_volume": D(30)}) if last_us[0] <= b.open_at < last_us[1] else b
        for b in bars
    ]
    elevated = classify_session_activity(_segment(busy, as_of))
    assert elevated.state == "elevated" and elevated.measurement("volume_ratio") == 3
    assert elevated.contradictions == ("variance ratio is typical while volume is elevated",)
    assert classify_session_activity(_segment(busy, as_of)).fingerprint() == elevated.fingerprint()
    short = classify_session_activity(_segment(bars[: 24 * 5], bars[24 * 5 - 1].end_at))
    assert short.quality == "warm_up" and short.state == "unknown"
    flat = [b.model_copy(update={"base_volume": D(0)}) for b in bars]
    assert classify_session_activity(_segment(flat, as_of)).quality == "domain"
    with pytest.raises(ValueError):
        classify_session_activity(_segment(bars, as_of), SessionActivityConfig(session="late"))


def test_window_stats_rejects_disordered_bars_and_marks_late_ones() -> None:
    start = utc(2026, 1, 15)
    first, second = bar(start), bar(start + HOUR)
    with pytest.raises(ValueError, match="ordered"):
        window_stats([first, first], HOUR, start, start + 2 * HOUR, start + 3 * HOUR)
    with pytest.raises(ValueError, match="ordered"):
        window_stats([second, first], HOUR, start, start + 2 * HOUR, start + 3 * HOUR)
    late = bar(start + HOUR, delay=HOUR)
    stats = window_stats([first, late], HOUR, start, start + 2 * HOUR, start + 2 * HOUR)
    assert stats.quality == "insufficient" and stats.observed == 1
    off_grid = window_stats([first, second], HOUR, start + HOUR / 2, start + HOUR * 3 / 2, start)
    assert off_grid.quality == "domain"


def test_revision_supersedes_events_and_windows_report_overlaps() -> None:
    day = date(2026, 1, 15)
    first = _calendar("1", utc(2026, 1, 1))
    second = _calendar("2", utc(2026, 1, 10), (day,))  # the revision closes the day
    registry = CalendarRegistry([first, second])
    assert len(current_events(registry, day, day, utc(2026, 1, 5))) == 2
    assert current_events(registry, day, day, utc(2026, 1, 12)) == ()
    assert current_events(registry, day, day, utc(2025, 12, 31)) == ()
    third = _calendar("3", utc(2026, 1, 11))
    repeated = tuple(e for c in (first, second, third) for e in scheduled_events(c, day, day))
    assert [e.calendar for e in latest_versions(repeated, utc(2026, 1, 12))] == ["XTST/v3"] * 2
    bars = hourly(utc(2026, 1, 15), 24)
    wide = event_windows(bars, HOUR, repeated, 5 * HOUR, 5 * HOUR, utc(2026, 1, 16))
    assert len(wide) == 2
    assert wide[0].overlapping == ("XTST:2026-01-15:core:phase_close",)
    with pytest.raises(ValueError, match="positive"):
        event_windows(bars, HOUR, repeated, timedelta(0), HOUR, utc(2026, 1, 16))
    misaligned = event_windows(bars, HOUR, repeated, HOUR / 2, HOUR / 2, utc(2026, 1, 16))
    assert {w.pre.quality for w in misaligned} == {"domain"}
    moved = EventObservation(
        event_id=wide[0].event_id,
        status="moved",
        occurred_at=utc(2026, 1, 15, 9),
        observed_at=utc(2026, 1, 15, 9),
        reference="fixture",
    )
    current = latest_versions(repeated, utc(2026, 1, 16))[0]
    assert view_event(current, [moved], utc(2026, 1, 16)).state == "moved"
    assert revision(first, second).schedule_changed is False


def test_windows_and_zones_reject_dst_traps_and_platform_differences() -> None:
    with pytest.raises(ValidationError, match="does not exist"):
        SessionWindow(name="x", zone="America/New_York", start=time(2, 30), end=time(5))
    with pytest.raises(ValidationError, match="ambiguous"):
        SessionWindow(name="x", zone="America/New_York", start=time(0), end=time(1, 30))
    for key in ("america/new_york", "America\\New_York", "C:/x"):
        with pytest.raises(ValueError):
            iana_zone(key)
