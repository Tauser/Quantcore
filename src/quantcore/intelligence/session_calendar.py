"""Conventional crypto sessions, crypto period boundaries and pinned IANA time zones.

Crypto trades around the clock, so "Asia", "Europe" and "US" sessions are research
conventions, never official hours. Each convention is versioned and declares its
windows as local wall-clock times in an IANA zone, so daylight saving time moves the
UTC boundaries exactly as the zone rules say. Official exchange hours live in
``market_calendar`` and require a qualified source.

Zones load from the ``tzdata`` package (ADR 0010), not from the operating system, so
Windows and Linux resolve the same rules and the IANA release is recorded.

Crypto period boundaries follow the Binance kline convention with ``timeZone`` 0:
days start at 00:00 UTC, weeks on Monday 00:00 UTC and months on day 1 00:00 UTC.
"""

import importlib
from collections.abc import Iterator
from dataclasses import dataclass
from datetime import UTC, date, datetime, time, timedelta
from functools import cache
from importlib import resources
from typing import Annotated, Literal, Self
from zoneinfo import ZoneInfo

from pydantic import AfterValidator, BaseModel, ConfigDict, Field, TypeAdapter, model_validator

from quantcore.domain.ohlcv import UTCTimestamp

_TIMESTAMP = TypeAdapter[datetime](UTCTimestamp)
_Frozen = ConfigDict(frozen=True, extra="forbid", strict=True)
WEEKDAYS = frozenset(range(5))
ALL_DAYS = frozenset(range(7))
OFF = "off"


def _nonblank(value: str) -> str:
    if not value.strip():
        raise ValueError("text fields must be nonblank")
    return value


Text = Annotated[str, AfterValidator(_nonblank)]


def tzdata_version() -> str:
    """IANA release shipped by the pinned ``tzdata`` package."""

    return str(importlib.import_module("tzdata").IANA_VERSION)


@cache
def _zone_keys() -> frozenset[str]:
    listing = resources.files("tzdata").joinpath("zones").read_text(encoding="utf-8")
    return frozenset(line.strip() for line in listing.splitlines() if line.strip())


@cache
def iana_zone(key: str) -> ZoneInfo:
    """Load ``key`` from the ``tzdata`` package; unknown keys raise ``ValueError``."""

    if key == "UTC":
        key = "Etc/UTC"
    # Exact, case-sensitive membership in the package list: a case-insensitive
    # file system (Windows) must not accept keys that Linux rejects.
    if key not in _zone_keys():
        raise ValueError(f"unknown IANA zone: {key}")
    node = resources.files("tzdata.zoneinfo").joinpath(*key.split("/"))
    with node.open("rb") as handle:
        return ZoneInfo.from_file(handle, key=key)


def local_instant(day: date, wall: time, zone: str) -> datetime:
    """UTC instant of a local wall-clock time; nonexistent or ambiguous times raise."""

    tz = iana_zone(zone)
    first = datetime.combine(day, wall, tzinfo=tz).replace(fold=0)
    instant = first.astimezone(UTC)
    if instant.astimezone(tz).replace(tzinfo=None) != datetime.combine(day, wall):
        raise ValueError(f"{day} {wall} does not exist in {zone} (DST gap)")
    if first.utcoffset() != first.replace(fold=1).utcoffset():
        raise ValueError(f"{day} {wall} is ambiguous in {zone} (DST fold)")
    return instant


@cache
def _transition_days(zone: str) -> tuple[date, ...]:
    """Local dates in 2000-2040 whose UTC offset changes (DST transitions)."""

    tz = iana_zone(zone)
    days = []
    day = date(2000, 1, 1)
    offset = datetime.combine(day, time(0), tzinfo=tz).utcoffset()
    while day < date(2041, 1, 1):
        following = day + timedelta(days=1)
        next_offset = datetime.combine(following, time(0), tzinfo=tz).utcoffset()
        if next_offset != offset:
            days.append(day)
        day, offset = following, next_offset
    return tuple(days)


class SessionWindow(BaseModel):
    """One named window in local wall-clock time, opening and closing on the same day."""

    model_config = _Frozen

    name: Text
    zone: Text
    start: time
    end: time
    weekdays: frozenset[int] = ALL_DAYS

    @model_validator(mode="after")
    def validate_window(self) -> Self:
        iana_zone(self.zone)
        if self.start.tzinfo is not None or self.end.tzinfo is not None:
            raise ValueError("session wall times must be naive local times")
        if self.end != time(0) and not self.start < self.end:
            raise ValueError("session must open before it closes on the same day")
        if not self.weekdays or not self.weekdays <= ALL_DAYS:
            raise ValueError("weekdays are 0 (Monday) to 6 (Sunday)")
        for day in _transition_days(self.zone):
            self.bounds(day)  # a wall time inside a DST gap or fold is rejected here
        return self

    def bounds(self, day: date) -> tuple[datetime, datetime]:
        start = local_instant(day, self.start, self.zone)
        if self.end == time(0):
            return start, local_instant(day + timedelta(days=1), self.end, self.zone)
        return start, local_instant(day, self.end, self.zone)


class SessionConvention(BaseModel):
    """Versioned research convention; ``official`` is always false by construction."""

    model_config = _Frozen

    name: Text
    version: Text
    windows: tuple[SessionWindow, ...] = Field(min_length=1)
    statement: Text
    official: Literal[False] = False

    @model_validator(mode="after")
    def validate_convention(self) -> Self:
        names = [window.name for window in self.windows]
        if len(set(names)) != len(names) or OFF in names or any("+" in n for n in names):
            raise ValueError("window names must be unique, without '+' or 'off'")
        return self

    @property
    def key(self) -> str:
        return f"{self.name}/v{self.version}"


@dataclass(frozen=True, slots=True)
class SessionInterval:
    """One occurrence of a window (or an overlap of windows) in UTC.

    ``local_date`` is the window's local date for ``window_intervals`` and the UTC
    date of the piece start for ``segments``.
    """

    name: str
    local_date: date
    start: datetime
    end: datetime


UTC_BLOCKS = SessionConvention(
    name="utc-blocks",
    version="1",
    windows=(
        SessionWindow(name="asia", zone="UTC", start=time(0), end=time(8)),
        SessionWindow(name="europe", zone="UTC", start=time(8), end=time(13)),
        SessionWindow(name="us", zone="UTC", start=time(13), end=time(21)),
        SessionWindow(name="late", zone="UTC", start=time(21), end=time(0)),
    ),
    statement="fixed UTC blocks of F3.4 session_of; a partition of the day without DST",
)
LOCAL_BUSINESS_HOURS = SessionConvention(
    name="local-business-hours",
    version="1",
    windows=(
        SessionWindow(name="asia", zone="Asia/Tokyo", start=time(9), end=time(17)),
        SessionWindow(name="europe", zone="Europe/London", start=time(8), end=time(17)),
        SessionWindow(name="us", zone="America/New_York", start=time(8), end=time(17)),
    ),
    statement=(
        "08:00/09:00-17:00 local business hours in Tokyo, London and New York, every "
        "day; a research convention that follows DST, not exchange trading hours"
    ),
)
CONVENTIONS = {item.key: item for item in (UTC_BLOCKS, LOCAL_BUSINESS_HOURS)}


def _utc(moment: datetime) -> datetime:
    return _TIMESTAMP.validate_python(moment)


def window_intervals(
    convention: SessionConvention, start: datetime, end: datetime
) -> tuple[SessionInterval, ...]:
    """Every window occurrence intersecting ``[start, end)``, ordered by start."""

    start, end = _utc(start), _utc(end)
    if not start < end:
        raise ValueError("interval must be nonempty")
    found = []
    for window in convention.windows:
        # Local dates around the UTC range cover offsets up to +-1 day.
        day = start.date() - timedelta(days=2)
        while day <= end.date() + timedelta(days=1):
            if day.weekday() in window.weekdays:
                low, high = window.bounds(day)
                if low < end and start < high:
                    found.append(SessionInterval(window.name, day, low, high))
            day += timedelta(days=1)
    return tuple(sorted(found, key=lambda item: (item.start, item.name)))


def sessions_at(convention: SessionConvention, moment: datetime) -> tuple[str, ...]:
    """Names of the windows active at ``moment`` (start inclusive, end exclusive)."""

    moment = _utc(moment)
    tick = timedelta(microseconds=1)
    names = {item.name for item in window_intervals(convention, moment, moment + tick)}
    return tuple(sorted(names))


def session_label(convention: SessionConvention, moment: datetime) -> str:
    """Active windows joined by '+', or 'off' outside every window."""

    return "+".join(sessions_at(convention, moment)) or OFF


def segments(
    convention: SessionConvention, start: datetime, end: datetime
) -> tuple[SessionInterval, ...]:
    """Split ``[start, end)`` into maximal pieces with one constant label.

    A piece labeled ``europe+us`` is an overlap; ``off`` is outside every window.
    ``local_date`` is the UTC date of the piece start.
    """

    start, end = _utc(start), _utc(end)
    occurrences = window_intervals(convention, start, end)
    cuts = sorted(
        {start, end} | {t for o in occurrences for t in (o.start, o.end) if start < t < end}
    )
    pieces: list[SessionInterval] = []
    for low, high in zip(cuts, cuts[1:], strict=False):
        names = sorted({o.name for o in occurrences if o.start <= low and high <= o.end})
        label = "+".join(names) or OFF
        if pieces and pieces[-1].name == label and pieces[-1].end == low:
            last = pieces.pop()
            pieces.append(SessionInterval(label, last.local_date, last.start, high))
        else:
            pieces.append(SessionInterval(label, low.date(), low, high))
    return tuple(pieces)


type CryptoPeriod = Literal["day", "week", "month"]
CRYPTO_BOUNDARY_CONVENTION = (
    "Binance kline intervals with timeZone 0 (UTC): 1d opens 00:00 UTC, 1w opens "
    "Monday 00:00 UTC, 1M opens on day 1 00:00 UTC"
)


def crypto_period(moment: datetime, period: CryptoPeriod) -> tuple[datetime, datetime]:
    """UTC ``[start, end)`` of the crypto day, week or month containing ``moment``."""

    moment = _utc(moment)
    day = datetime.combine(moment.date(), time(0), tzinfo=UTC)
    if period == "day":
        return day, day + timedelta(days=1)
    if period == "week":
        start = day - timedelta(days=moment.weekday())
        return start, start + timedelta(days=7)
    start = day.replace(day=1)
    following = (start + timedelta(days=32)).replace(day=1)
    return start, following


def crypto_boundaries(start: datetime, end: datetime, period: CryptoPeriod) -> Iterator[datetime]:
    """Period openings in ``(start, end]``, the closes a crypto calendar marks."""

    start, end = _utc(start), _utc(end)
    current = crypto_period(start, period)[1]
    while current <= end:
        yield current
        current = crypto_period(current, period)[1]
