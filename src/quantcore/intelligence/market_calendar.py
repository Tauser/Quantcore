"""Official exchange calendars, their versions and scheduled versus observed events.

An ``ExchangeCalendar`` is one version of an exchange schedule copied from a named
official source. It covers an explicit range of local dates; any date outside it
raises ``CoverageError`` instead of guessing a trading day. Holidays and early
closes are only those the source lists, with the source's own wording kept for
verification (``scripts/verify_calendar_sources.py``).

Three times are kept apart:

* scheduled (previsto): when the source says an event happens;
* known (conhecido): when this system could know that schedule, by default the
  retrieval time of the source; a later revision is invisible before it is known;
* occurred (ocorrido): an observation recorded separately, with its own receipt.

A point-in-time query (``CalendarRegistry.at``) only sees versions known at the
cutoff. Descriptive studies may use the latest version with hindsight, and must say
so (``knowledge="retrospective"``).
"""

from collections.abc import Iterable
from dataclasses import dataclass
from datetime import date, datetime, time, timedelta
from typing import Literal, Self

from pydantic import BaseModel, ConfigDict, Field, TypeAdapter, model_validator

from quantcore.domain.ohlcv import UTCTimestamp
from quantcore.intelligence.session_calendar import WEEKDAYS, Text, iana_zone, local_instant

_Frozen = ConfigDict(frozen=True, extra="forbid", strict=True)
_TIMESTAMP = TypeAdapter[datetime](UTCTimestamp)
type Knowledge = Literal["point_in_time", "retrospective"]


class CoverageError(LookupError):
    """The calendar version does not cover the requested date."""


class CalendarSource(BaseModel):
    """Where a calendar version came from and when it was read."""

    model_config = _Frozen

    publisher: Text
    url: Text
    retrieved_at: UTCTimestamp
    published_on: date | None = None
    covers: Text

    @model_validator(mode="after")
    def validate_source(self) -> Self:
        if not self.url.startswith("https://"):
            raise ValueError("calendar sources must be https URLs")
        return self


class Phase(BaseModel):
    """One continuous regular trading phase in local wall-clock time."""

    model_config = _Frozen

    name: Text
    open: time
    close: time

    @model_validator(mode="after")
    def validate_phase(self) -> Self:
        if not self.open < self.close:
            raise ValueError("phase must open before it closes")
        return self


class Closure(BaseModel):
    """A listed non-trading date, with the source wording."""

    model_config = _Frozen

    day: date
    name: Text
    source_text: Text


class EarlyClose(BaseModel):
    """A listed shortened day: the last phase closes at ``close`` local time."""

    model_config = _Frozen

    day: date
    close: time
    source_text: Text


class ExchangeCalendar(BaseModel):
    """One version of an official exchange schedule over a covered date range."""

    model_config = _Frozen

    exchange: Text
    zone: Text
    version: Text
    phases: tuple[Phase, ...] = Field(min_length=1)
    trading_weekdays: frozenset[int] = WEEKDAYS
    coverage_start: date
    coverage_end: date
    closures: tuple[Closure, ...] = ()
    early_closes: tuple[EarlyClose, ...] = ()
    sources: tuple[CalendarSource, ...] = Field(min_length=1)
    known_at: UTCTimestamp

    @model_validator(mode="after")
    def validate_calendar(self) -> Self:
        iana_zone(self.zone)
        if not self.coverage_start <= self.coverage_end:
            raise ValueError("coverage must be a nonempty date range")
        if any(self.known_at < item.retrieved_at for item in self.sources):
            raise ValueError("a calendar cannot be known before its source was read")
        for left, right in zip(self.phases, self.phases[1:], strict=False):
            if not left.close <= right.open:
                raise ValueError("phases must be ordered and disjoint")
        days = [item.day for item in self.closures]
        early = [item.day for item in self.early_closes]
        if len(set(days)) != len(days) or len(set(early)) != len(early):
            raise ValueError("closures and early closes must be unique per day")
        for day in (*days, *early):
            if not self.coverage_start <= day <= self.coverage_end:
                raise ValueError(f"{day} lies outside the declared coverage")
        for item in self.early_closes:
            if item.day in days or item.day.weekday() not in self.trading_weekdays:
                raise ValueError(f"early close on {item.day} is not a trading day")
            if not self.phases[-1].open < item.close < self.phases[-1].close:
                raise ValueError(f"early close on {item.day} must fall inside the last phase")
        return self

    @property
    def key(self) -> str:
        return f"{self.exchange}/v{self.version}"

    def covers(self, day: date) -> bool:
        return self.coverage_start <= day <= self.coverage_end

    def day_status(self, day: date) -> Literal["trading", "early_close", "closure", "weekend"]:
        if not self.covers(day):
            raise CoverageError(f"{self.key} does not cover {day}")
        if any(item.day == day for item in self.closures):
            return "closure"
        if day.weekday() not in self.trading_weekdays:
            return "weekend"
        if any(item.day == day for item in self.early_closes):
            return "early_close"
        return "trading"


@dataclass(frozen=True, slots=True)
class MarketSession:
    """One regular trading phase of one local date, in UTC."""

    exchange: str
    calendar: str
    local_date: date
    phase: str
    open_at: datetime
    close_at: datetime
    early_close: bool


def trading_sessions(
    calendar: ExchangeCalendar, first: date, last: date
) -> tuple[MarketSession, ...]:
    """Regular phases of every trading date in ``[first, last]``; uncovered dates raise."""

    if not calendar.covers(first) or not calendar.covers(last):
        raise CoverageError(
            f"{calendar.key} covers {calendar.coverage_start}..{calendar.coverage_end}"
        )
    early = {item.day: item.close for item in calendar.early_closes}
    found = []
    day = first
    while day <= last:
        if calendar.day_status(day) in {"trading", "early_close"}:
            for index, phase in enumerate(calendar.phases):
                close = phase.close
                shortened = day in early and index == len(calendar.phases) - 1
                if shortened:
                    close = early[day]
                found.append(
                    MarketSession(
                        calendar.exchange,
                        calendar.key,
                        day,
                        phase.name,
                        local_instant(day, phase.open, calendar.zone),
                        local_instant(day, close, calendar.zone),
                        shortened,
                    )
                )
        day += timedelta(days=1)
    return tuple(found)


type MarketStatus = Literal["open", "closed", "closure", "weekend", "uncovered"]


def market_status(calendar: ExchangeCalendar, moment: datetime) -> MarketStatus:
    """Whether the exchange is in a regular phase at ``moment``, per this version."""

    moment = _TIMESTAMP.validate_python(moment)
    day = moment.astimezone(iana_zone(calendar.zone)).date()
    if not calendar.covers(day):
        return "uncovered"
    status = calendar.day_status(day)
    if status in {"closure", "weekend"}:
        return "closure" if status == "closure" else "weekend"
    if any(s.open_at <= moment < s.close_at for s in trading_sessions(calendar, day, day)):
        return "open"
    return "closed"


@dataclass(frozen=True, slots=True)
class CalendarRevision:
    """Dates whose status changed between two versions of the same exchange."""

    exchange: str
    previous: str
    current: str
    added_closures: tuple[date, ...]
    removed_closures: tuple[date, ...]
    changed_early_closes: tuple[date, ...]
    schedule_changed: bool


def revision(previous: ExchangeCalendar, current: ExchangeCalendar) -> CalendarRevision:
    if previous.exchange != current.exchange or not previous.known_at < current.known_at:
        raise ValueError("a revision compares an older and a newer version of one exchange")
    old = {item.day for item in previous.closures}
    new = {item.day for item in current.closures}
    old_early = {item.day: item.close for item in previous.early_closes}
    new_early = {item.day: item.close for item in current.early_closes}
    changed = {
        d for d in old_early.keys() | new_early.keys() if old_early.get(d) != new_early.get(d)
    }
    return CalendarRevision(
        current.exchange,
        previous.key,
        current.key,
        tuple(sorted(new - old)),
        tuple(sorted(old - new)),
        tuple(sorted(changed)),
        (previous.zone, previous.phases, previous.trading_weekdays)
        != (current.zone, current.phases, current.trading_weekdays)
        or (previous.coverage_start, previous.coverage_end)
        != (current.coverage_start, current.coverage_end),
    )


class CalendarRegistry:
    """Versions per exchange; point-in-time lookups only see versions already known."""

    def __init__(self, calendars: Iterable[ExchangeCalendar]) -> None:
        self._versions: dict[str, list[ExchangeCalendar]] = {}
        for item in calendars:
            versions = self._versions.setdefault(item.exchange, [])
            if any(v.version == item.version or v.known_at == item.known_at for v in versions):
                raise ValueError(f"duplicate version or knowledge time for {item.key}")
            versions.append(item)
        for versions in self._versions.values():
            versions.sort(key=lambda v: v.known_at)

    def exchanges(self) -> tuple[str, ...]:
        return tuple(sorted(self._versions))

    def at(self, exchange: str, as_of: datetime) -> ExchangeCalendar | None:
        """Latest version known at ``as_of``; ``None`` if nothing was known yet."""

        cutoff = _TIMESTAMP.validate_python(as_of)
        known = [v for v in self._versions.get(exchange, ()) if v.known_at <= cutoff]
        return known[-1] if known else None

    def latest(self, exchange: str) -> ExchangeCalendar:
        """Newest version, for retrospective (hindsight) descriptive studies only."""

        return self._versions[exchange][-1]

    def history(self, exchange: str) -> tuple[ExchangeCalendar, ...]:
        return tuple(self._versions.get(exchange, ()))


type EventKind = Literal["phase_open", "phase_close"]


class ScheduledEvent(BaseModel):
    """An event as scheduled by one calendar version (previsto) and when it was known."""

    model_config = _Frozen

    event_id: Text
    exchange: Text
    kind: EventKind
    phase: Text
    scheduled_at: UTCTimestamp
    calendar: Text
    known_at: UTCTimestamp
    early_close: bool = False


class EventObservation(BaseModel):
    """What was observed about a scheduled event (ocorrido) and when it was recorded."""

    model_config = _Frozen

    event_id: Text
    status: Literal["occurred", "cancelled", "moved"]
    occurred_at: UTCTimestamp | None
    observed_at: UTCTimestamp
    reference: Text

    @model_validator(mode="after")
    def validate_observation(self) -> Self:
        if (self.status == "cancelled") != (self.occurred_at is None):
            raise ValueError("only a cancelled event has no occurrence time")
        if self.occurred_at is not None and self.occurred_at > self.observed_at:
            raise ValueError("an occurrence cannot be observed before it happens")
        return self


type EventState = Literal[
    "not_known", "scheduled", "due_unconfirmed", "occurred", "cancelled", "moved"
]


@dataclass(frozen=True, slots=True)
class EventView:
    """An event as visible at a cutoff."""

    event: ScheduledEvent
    state: EventState
    observation: EventObservation | None


def scheduled_events(
    calendar: ExchangeCalendar, first: date, last: date
) -> tuple[ScheduledEvent, ...]:
    """Open and close events of every regular phase in ``[first, last]``."""

    events = []
    for item in trading_sessions(calendar, first, last):
        for kind, moment in (("phase_open", item.open_at), ("phase_close", item.close_at)):
            events.append(
                ScheduledEvent(
                    event_id=f"{calendar.exchange}:{item.local_date}:{item.phase}:{kind}",
                    exchange=calendar.exchange,
                    kind=kind,
                    phase=item.phase,
                    scheduled_at=moment,
                    calendar=calendar.key,
                    known_at=calendar.known_at,
                    early_close=item.early_close and kind == "phase_close",
                )
            )
    return tuple(sorted(events, key=lambda e: (e.scheduled_at, e.event_id)))


def view_event(
    event: ScheduledEvent, observations: Iterable[EventObservation], as_of: datetime
) -> EventView:
    """Separate what was scheduled, known and observed at ``as_of``.

    This views one version of the event; pick the current version first with
    ``session_metrics.current_events`` when several versions exist.
    """

    cutoff = _TIMESTAMP.validate_python(as_of)
    if event.known_at > cutoff:
        return EventView(event, "not_known", None)
    seen = sorted(
        (o for o in observations if o.event_id == event.event_id and o.observed_at <= cutoff),
        key=lambda o: o.observed_at,
    )
    if seen:
        return EventView(event, seen[-1].status, seen[-1])
    return EventView(
        event, "due_unconfirmed" if event.scheduled_at <= cutoff else "scheduled", None
    )


def overlapping_events(
    events: Iterable[ScheduledEvent], before: timedelta, after: timedelta
) -> tuple[tuple[str, str], ...]:
    """Pairs of events whose windows ``[t - before, t + after)`` intersect."""

    if before < timedelta(0) or after < timedelta(0) or before + after <= timedelta(0):
        raise ValueError("event window must be nonempty with nonnegative sides")
    ordered = sorted(events, key=lambda e: (e.scheduled_at, e.event_id))
    pairs = []
    for index, left in enumerate(ordered):
        for right in ordered[index + 1 :]:
            if right.scheduled_at - before >= left.scheduled_at + after:
                break
            pairs.append((left.event_id, right.event_id))
    return tuple(pairs)


def current_events(
    registry: CalendarRegistry, first: date, last: date, as_of: datetime
) -> tuple[ScheduledEvent, ...]:
    """Events in ``[first, last]`` of the newest version of each exchange known at ``as_of``.

    Older versions are superseded as a whole, so an event that a revision removed
    (a new closure) disappears, and nothing is visible before any version is known.
    """

    found: list[ScheduledEvent] = []
    for exchange in registry.exchanges():
        calendar = registry.at(exchange, as_of)
        if calendar is not None:
            found.extend(scheduled_events(calendar, first, last))
    return tuple(sorted(found, key=lambda e: (e.scheduled_at, e.event_id)))


def latest_versions(
    events: Iterable[ScheduledEvent], as_of: datetime
) -> tuple[ScheduledEvent, ...]:
    """Keep, per event id, the newest version known at ``as_of`` (no double counting)."""

    cutoff = _TIMESTAMP.validate_python(as_of)
    newest: dict[str, ScheduledEvent] = {}
    for event in events:
        if event.known_at <= cutoff:
            kept = newest.get(event.event_id)
            if kept is None or kept.known_at < event.known_at:
                newest[event.event_id] = event
    return tuple(sorted(newest.values(), key=lambda e: (e.scheduled_at, e.event_id)))
