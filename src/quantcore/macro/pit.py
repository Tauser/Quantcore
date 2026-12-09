"""Point-in-time reads of vintaged series, changes, surprise and releases (F8.1).

Everything takes the *cutoff* explicitly. A value is visible from the day after its vintage
date (see ``Observation.known_at``); a later revision is invisible before that. A surprise
needs a consensus that was demonstrably known before the release; none is ever filled in,
guessed or taken from the future, so without one the surprise is ``unavailable`` and says
why. Changes are descriptive differences of values as known at the cutoff, not
surprises. Associations with market returns carry their sample size and are never read as
causation.
"""

from bisect import bisect_right
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import UTC, date, datetime, time, timedelta
from decimal import Decimal, localcontext
from typing import Literal

from pydantic import BaseModel, ConfigDict

from quantcore.domain.ohlcv import ExactDecimal, UTCTimestamp
from quantcore.execution.model import CONTEXT
from quantcore.macro.contracts import Knowledge, Observation
from quantcore.macro.store import MacroStore

_Frozen = ConfigDict(frozen=True, extra="forbid", strict=True)
_ZERO = Decimal(0)

type ReadingKind = Literal["initial", "revised"]
type ChangeKind = Literal["diff", "pct", "yoy_pct"]


@dataclass(frozen=True, slots=True)
class Reading:
    period: date
    value: Decimal | None
    vintage: date
    known_at: datetime
    kind: ReadingKind


def as_of(rows: Sequence[Observation], cutoff: datetime) -> list[Reading]:
    """The value of each period as the source reported it at ``cutoff`` (never later)."""

    firsts: dict[date, date] = {}
    best: dict[date, Observation] = {}
    for row in rows:
        firsts[row.period] = min(firsts.get(row.period, row.realtime_start), row.realtime_start)
        if row.known_at > cutoff:
            continue
        held = best.get(row.period)
        if held is None or row.realtime_start > held.realtime_start:
            best[row.period] = row
    return [
        Reading(
            period,
            row.value,
            row.realtime_start,
            row.known_at,
            "initial" if row.realtime_start == firsts[period] else "revised",
        )
        for period, row in sorted(best.items())
    ]


def initial_releases(rows: Sequence[Observation]) -> list[Reading]:
    """The first value ever published for each period (what a release day delivered)."""

    first: dict[date, Observation] = {}
    for row in rows:
        held = first.get(row.period)
        if held is None or row.realtime_start < held.realtime_start:
            first[row.period] = row
    return [
        Reading(p, r.value, r.realtime_start, r.known_at, "initial")
        for p, r in sorted(first.items())
    ]


def revision_history(rows: Sequence[Observation], period: date) -> list[Observation]:
    return sorted((r for r in rows if r.period == period), key=lambda r: r.realtime_start)


class Change(BaseModel):
    model_config = _Frozen

    period: date
    previous_period: date
    value: ExactDecimal
    previous: ExactDecimal
    change: ExactDecimal
    kind: ChangeKind
    known_at: UTCTimestamp


def changes(readings: Sequence[Reading], kind: ChangeKind = "diff") -> list[Change]:
    """Differences between consecutive known values; missing values break the chain.

    ``yoy_pct`` compares a period with the same period a year earlier, so it needs both
    to be present. These are descriptive changes of what was known, not surprises.
    """

    by_period = {r.period: r for r in readings if r.value is not None}
    out: list[Change] = []
    ordered = sorted(by_period)
    for index, period in enumerate(ordered):
        if kind == "yoy_pct":
            # Only monthly and quarterly periods have a same-period-last-year: the first
            # of the same month one year earlier, exactly; otherwise the change is skipped.
            before = by_period.get(date(period.year - 1, period.month, period.day))
        else:
            before = by_period[ordered[index - 1]] if index else None
        if before is None:
            continue
        current = by_period[period]
        assert current.value is not None and before.value is not None
        with localcontext(CONTEXT):
            if kind == "diff":
                delta = current.value - before.value
            elif before.value == 0:
                continue
            else:
                delta = current.value / before.value - 1
        out.append(
            Change(
                period=period,
                previous_period=before.period,
                value=current.value,
                previous=before.value,
                change=delta,
                kind=kind,
                known_at=max(current.known_at, before.known_at),
            )
        )
    return out


class Consensus(BaseModel):
    """An expectation and when it was demonstrably known (never inferred)."""

    model_config = _Frozen

    series_id: str
    period: date
    value: ExactDecimal
    known_at: UTCTimestamp
    source: str


class Surprise(BaseModel):
    model_config = _Frozen

    period: date
    value: ExactDecimal | None
    unavailable_reason: str | None
    release_known_at: UTCTimestamp | None = None


def surprise(reading: Reading, consensus: Consensus | None) -> Surprise:
    """Initial release minus the consensus, only if that consensus preceded the release."""

    def none(reason: str) -> Surprise:
        return Surprise(
            period=reading.period,
            value=None,
            unavailable_reason=reason,
            release_known_at=reading.known_at,
        )

    if consensus is None:
        return none("no_consensus_known")
    if consensus.period != reading.period:
        return none("consensus_for_another_period")
    if reading.kind != "initial":
        return none("a_revised_value_is_not_the_release")
    if reading.value is None:
        return none("value_missing")
    # The sources give the release *day*, not the hour: only a consensus that predates the
    # start of that day is demonstrably earlier than the release.
    if consensus.known_at >= datetime.combine(reading.vintage, time.min, UTC):
        return none("consensus_not_known_before_the_release")
    return Surprise(
        period=reading.period,
        value=reading.value - consensus.value,
        unavailable_reason=None,
        release_known_at=reading.known_at,
    )


class ReleaseEvent(BaseModel):
    """A release date as the calendar knew it: scheduled, occurred, and how it was learned."""

    model_config = _Frozen

    release_id: int
    day: date
    state: Literal["scheduled", "occurred"]
    knowledge: Knowledge
    listed_at: UTCTimestamp
    usable_from: UTCTimestamp


def release_events(
    store: MacroStore, release_id: int, cutoff: datetime, *, retrospective: bool = False
) -> list[ReleaseEvent]:
    """Release dates visible at ``cutoff``.

    A date counts only if it was listed (collected) by the cutoff, unless ``retrospective``
    is set; a date listed after it had already passed is ``retrospective`` knowledge and is
    flagged so a study cannot mistake it for point-in-time. The sources give dates, so an
    event is ``occurred`` only once its day has fully passed in UTC.
    """

    events: list[ReleaseEvent] = []
    for day, listed in store.release_dates(release_id):
        if listed > cutoff and not retrospective:
            continue
        cutoff = cutoff.astimezone(UTC)
        usable = datetime.combine(day + timedelta(days=1), time.min, UTC)
        before = listed < datetime.combine(day, datetime.min.time(), listed.tzinfo)
        events.append(
            ReleaseEvent(
                release_id=release_id,
                day=day,
                state="occurred" if usable <= cutoff else "scheduled",
                knowledge="point_in_time" if before else "retrospective",
                listed_at=listed,
                usable_from=usable,
            )
        )
    return events


class Association(BaseModel):
    model_config = _Frozen

    n: int
    pearson: ExactDecimal | None
    undefined_reason: str | None
    reliable: bool
    note: str = (
        "association between released changes and later market returns; releases cluster in "
        "time and the sample is small: not causation, not a prediction"
    )


def forward_return(
    closes: Sequence[tuple[datetime, Decimal]], at: datetime, horizon: timedelta
) -> Decimal | None:
    """Return from the last close at or before ``at`` to the first at or after ``at + horizon``.

    ``closes`` must be time ordered. A market closed in between simply has no close there, so
    the window stretches to the next one instead of inventing a price.
    """

    times = [t for t, _ in closes]
    start = bisect_right(times, at) - 1
    end = bisect_right(times, at + horizon - timedelta(microseconds=1))
    if start < 0 or end >= len(closes) or end <= start:
        return None
    with localcontext(CONTEXT):
        return closes[end][1] / closes[start][1] - 1


def association(
    changes_: Sequence[Change],
    closes: Sequence[tuple[datetime, Decimal]],
    horizon: timedelta,
    *,
    min_pairs: int = 30,
) -> Association:
    """Pearson correlation of each change with the market return that follows its release."""

    xs: list[Decimal] = []
    ys: list[Decimal] = []
    for item in changes_:
        ret = forward_return(closes, item.known_at, horizon)
        if ret is not None:
            xs.append(item.change)
            ys.append(ret)
    n = len(xs)
    if n < 3:
        return Association(n=n, pearson=None, undefined_reason="fewer_than_3_pairs", reliable=False)
    with localcontext(CONTEXT):
        mx, my = sum(xs, _ZERO) / n, sum(ys, _ZERO) / n
        sxx = sum(((x - mx) ** 2 for x in xs), _ZERO)
        syy = sum(((y - my) ** 2 for y in ys), _ZERO)
        if sxx == 0 or syy == 0:
            return Association(n=n, pearson=None, undefined_reason="zero_variance", reliable=False)
        sxy = sum(((x - mx) * (y - my) for x, y in zip(xs, ys, strict=True)), _ZERO)
        r = sxy / (sxx * syy).sqrt()
    return Association(n=n, pearson=r, undefined_reason=None, reliable=n >= min_pairs)


class MacroEvent(BaseModel):
    """One initial release as an event for a study (EH-04 input; no causal claim).

    ``instant`` is the first moment the value was usable, so a study cannot place the event
    earlier than a consumer could have known it. ``knowledge`` is ``retrospective`` when the
    vintage history was read after the fact (always the case for history collected today).
    """

    model_config = _Frozen

    event_id: str
    series_id: str
    period: date
    instant: UTCTimestamp
    initial_value: ExactDecimal | None
    change_vs_previous_initial: ExactDecimal | None
    knowledge: Knowledge
    surprise_unavailable_reason: str = "no_consensus_known"


def macro_events(
    rows: Sequence[Observation], collected_at: datetime, *, series_id: str
) -> list[MacroEvent]:
    """Initial releases as events, ordered; the change is between consecutive initial values."""

    first = initial_releases(rows)
    out: list[MacroEvent] = []
    previous: Reading | None = None
    for reading in first:
        delta = None
        if previous is not None and previous.value is not None and reading.value is not None:
            delta = reading.value - previous.value
        out.append(
            MacroEvent(
                event_id=f"macro:{series_id}:{reading.period.isoformat()}:{reading.vintage.isoformat()}",
                series_id=series_id,
                period=reading.period,
                instant=reading.known_at,
                initial_value=reading.value,
                change_vs_previous_initial=delta,
                knowledge="point_in_time" if collected_at <= reading.known_at else "retrospective",
            )
        )
        previous = reading
    return out
