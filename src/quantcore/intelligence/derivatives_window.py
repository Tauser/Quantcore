"""Point-in-time grids of qualified USD-M derivative observations (F3.3).

* ``MetricWindow`` places one metric of one instrument on a regular grid
  ``start + k * step`` (k >= 1). In ``event`` mode a grid point takes the
  observation whose event time is within ``tolerance`` of it (periodic series such
  as open interest, long/short ratios and final candles). In ``latest`` mode it takes
  the value in force at the grid time, as known at the cutoff, if it is no older
  than ``max_age`` (funding and stream prices). Only receipts committed by the cutoff
  count. Missing points are never imputed; only the trailing contiguous run is used.
* ``LiquidationWindow`` buckets observed force orders. The feed is a sampled
  snapshot stream, so a bucket is known only inside a declared coverage interval;
  outside it the bucket is missing, never zero.

Identical deliveries of one event are deduplicated; differing values for one event
make the window ``insufficient``. Every USD-M input is ``research_only`` (ADR 0008).
"""

from bisect import bisect_left, bisect_right
from collections.abc import Iterable, Sequence
from dataclasses import dataclass, replace
from datetime import datetime, timedelta
from decimal import Decimal
from typing import Literal, cast

from pydantic import TypeAdapter

from quantcore.domain.futures import (
    FundingRate,
    FuturesCandle,
    FuturesObservation,
    IndexPrice,
    Liquidation,
    LongShortRatio,
    MarkPrice,
    OpenInterest,
)
from quantcore.domain.ohlcv import UTCTimestamp
from quantcore.intelligence.evidence import EvidenceInput, EvidenceQuality
from quantcore.intelligence.flow_window import VALIDITY_STEPS
from quantcore.quantitative.contracts import SeriesId

_STAMP = TypeAdapter[datetime](UTCTimestamp)

type Metric = Literal[
    "close",
    "quote_volume",
    "open_interest",
    "funding_applied",
    "funding_announced",
    "mark_price",
    "index_price",
    "long_global_accounts",
    "long_top_accounts",
    "long_top_positions",
]
METRICS: tuple[Metric, ...] = (
    "close",
    "quote_volume",
    "open_interest",
    "funding_applied",
    "funding_announced",
    "mark_price",
    "index_price",
    "long_global_accounts",
    "long_top_accounts",
    "long_top_positions",
)
#: Observation population of each metric. Mark, index and announced funding arrive
#: in the same mark-price stream message, so they share one source identity.
_SOURCE: dict[Metric, str] = {
    "close": "binance-usdm-klines",
    "quote_volume": "binance-usdm-klines",
    "open_interest": "binance-usdm-open-interest",
    "funding_applied": "binance-usdm-funding-history",
    "funding_announced": "binance-usdm-mark-stream",
    "mark_price": "binance-usdm-mark-stream",
    "index_price": "binance-usdm-mark-stream",
    "long_global_accounts": "binance-usdm-long-short-global-accounts",
    "long_top_accounts": "binance-usdm-long-short-top-accounts",
    "long_top_positions": "binance-usdm-long-short-top-positions",
}
LIQUIDATION_SOURCE = "binance-force-orders"
_POPULATION = {
    "long_global_accounts": "global_accounts",
    "long_top_accounts": "top_accounts",
    "long_top_positions": "top_positions",
}


def _unit(metric: Metric, base: str, quote: str) -> str:
    if metric in ("close", "quote_volume", "mark_price", "index_price"):
        return quote
    if metric == "open_interest":
        return base
    if metric.startswith("funding"):
        return "rate per funding interval"
    return "fraction of the population long"


def _value(
    row: FuturesObservation, metric: Metric, resolution: str | None
) -> tuple[datetime, Decimal] | None:
    """Event time and value of ``row`` for ``metric``, or None if it is another series."""

    data = row.data
    event = row.event_at
    if event is None:
        return None
    match metric:
        case "close" | "quote_volume":
            if isinstance(data, FuturesCandle) and data.final and data.interval == resolution:
                return data.end_at, data.close if metric == "close" else data.quote_volume
        case "open_interest":
            if isinstance(data, OpenInterest) and data.period == resolution:
                return event, data.base_quantity
        case "funding_applied":
            if isinstance(data, FundingRate) and data.state == "applied":
                return data.effective_at, data.rate
        case "funding_announced":
            if isinstance(data, FundingRate) and data.state == "announced":
                return event, data.rate
        case "mark_price":
            if isinstance(data, MarkPrice):
                return event, data.price
        case "index_price":
            if isinstance(data, IndexPrice):
                return event, data.price
        case _:
            if (
                isinstance(data, LongShortRatio)
                and data.population == _POPULATION[metric]
                and data.period == resolution
            ):
                return event, data.long_fraction
    return None


@dataclass(frozen=True, slots=True)
class MetricPoint:
    """Value at grid time ``at``, from the observation at ``event_at``."""

    at: datetime
    value: Decimal
    event_at: datetime
    available_at: datetime
    reference: str


def _run[T](points: list[T | None]) -> tuple[tuple[T, ...], bool]:
    """Trailing contiguous run and whether an earlier known point was cut off."""

    run: list[T] = []
    for point in reversed(points):
        if point is None:
            if run:
                break
            continue
        run.append(point)
    run.reverse()
    cut = len(run) < sum(1 for point in points if point is not None)
    return tuple(run), cut


@dataclass(frozen=True, slots=True)
class MetricWindow:
    series: SeriesId
    metric: Metric
    mode: Literal["event", "latest"]
    step: timedelta
    as_of: datetime
    points: tuple[MetricPoint, ...]
    quality: EvidenceQuality
    note: str
    missing: int
    duplicates: int
    conflicts: int

    @property
    def last_end(self) -> datetime:
        return self.points[-1].at

    @property
    def has_data(self) -> bool:
        return bool(self.points)

    @property
    def values(self) -> tuple[Decimal, ...]:
        return tuple(point.value for point in self.points)

    def evidence_input(self) -> EvidenceInput:
        return EvidenceInput(
            series=self.series,
            step=self.step,
            window_start=self.points[0].at - self.step,
            window_end=self.points[-1].at,
            available_at=max(point.available_at for point in self.points),
            count=len(self.points),
        )

    def references(self) -> tuple[str, ...]:
        return tuple(dict.fromkeys(point.reference for point in self.points))


def _validate_grid(
    start: datetime, step: timedelta, as_of: datetime, required: int, stale_after: int
) -> tuple[datetime, datetime]:
    begin, cutoff = _STAMP.validate_python(start), _STAMP.validate_python(as_of)
    if (
        not isinstance(step, timedelta)
        or step <= timedelta(0)
        or required < 1
        or not 1 <= stale_after <= VALIDITY_STEPS
        or cutoff < begin
    ):
        raise ValueError("positive step, requirement and staleness and a later cutoff required")
    return begin, cutoff


def _grade(
    points: list[MetricPoint | None],
    *,
    cutoff: datetime,
    step: timedelta,
    required: int,
    stale_after: int,
    conflicts: int,
) -> tuple[tuple[MetricPoint, ...], EvidenceQuality, str]:
    run, cut = _run(points)
    quality: EvidenceQuality
    if conflicts:
        return run, "insufficient", f"{conflicts} events with conflicting values"
    if not run:
        quality, note = "unavailable", "no qualified point at the cutoff"
    elif cutoff >= run[-1].at + step * stale_after:
        quality, note = "stale", "the last point is stale at the cutoff"
    elif len(run) < required:
        quality = "gap" if cut else "warm_up"
        note = f"{len(run)} contiguous points, {required} required"
    else:
        quality, note = "valid", ""
    return run, quality, note


def align(windows: tuple[MetricWindow, ...]) -> tuple[MetricWindow, ...]:
    """Trim valid windows to their latest common grid time.

    Sources publish a period at different delays, so one window can already hold
    the newest point while another does not. Each window keeps only points up to
    the earliest last point among them; staleness is still judged per window.
    Windows that are not valid, or that lack that grid time, are left unchanged so
    the rules abstain on them.
    """

    usable = [window for window in windows if window.quality == "valid" and window.points]
    if len(usable) != len(windows):
        return windows
    common = min(window.points[-1].at for window in windows)
    trimmed = []
    for window in windows:
        points = tuple(point for point in window.points if point.at <= common)
        if not points or points[-1].at != common:
            return windows
        trimmed.append(replace(window, points=points))
    return tuple(trimmed)


def metric_window(
    observations: Iterable[FuturesObservation],
    *,
    metric: Metric,
    start: datetime,
    step: timedelta,
    as_of: datetime,
    required: int,
    resolution: str | None = None,
    mode: Literal["event", "latest"] = "event",
    tolerance: timedelta = timedelta(0),
    max_age: timedelta | None = None,
    stale_after: int = 2,
) -> MetricWindow:
    """Grid one metric of one instrument; rows of other series are ignored.

    ``resolution`` is the candle interval for ``close``/``quote_volume`` and the
    source period for open interest and long/short ratios.
    """

    begin, cutoff = _validate_grid(start, step, as_of, required, stale_after)
    if metric not in METRICS:
        raise ValueError(f"unknown derivative metric: {metric}")
    periodic = metric in ("close", "quote_volume", "open_interest") or metric in _POPULATION
    if periodic and resolution is None:
        raise ValueError("periodic metrics require a resolution")
    if tolerance < timedelta(0) or tolerance * 2 >= step:
        raise ValueError("tolerance must be nonnegative and below half a step")
    if mode == "latest" and (max_age is None or max_age <= timedelta(0)):
        raise ValueError("latest mode requires a positive max_age")
    rows = tuple(observations)
    if not rows:
        raise ValueError("derivative observations are required")
    instrument = rows[0].instrument
    if any(row.instrument != instrument for row in rows):
        raise ValueError("a metric window cannot mix instruments")
    chosen: dict[datetime, tuple[Decimal, FuturesObservation]] = {}
    duplicates = 0
    conflicting: set[datetime] = set()
    for row in rows:
        if (
            row.temporal_status != "qualified"
            or row.committed_at is None
            or row.committed_at > cutoff
        ):
            continue
        found = _value(row, metric, resolution)
        if found is None:
            continue
        event, value = found
        old = chosen.get(event)
        if old is None:
            chosen[event] = (value, row)
            continue
        if old[0] != value:
            conflicting.add(event)
            continue
        duplicates += 1
        if row.committed_at < cast(datetime, old[1].committed_at):
            chosen[event] = (value, row)
    events = sorted(event for event in chosen if event not in conflicting)
    points: list[MetricPoint | None] = []
    position = 0
    ambiguous = 0
    moment = begin + step
    while moment <= cutoff:
        point = None
        if mode == "event":
            low = bisect_left(events, moment - tolerance)
            near = events[low : bisect_right(events, moment + tolerance)]
            if len({chosen[e][0] for e in near}) > 1:
                ambiguous += 1
            elif near:
                event = min(near, key=lambda e: (abs(e - moment), e))
                point = _point(moment, event, *chosen[event])
        else:
            while position < len(events) and events[position] <= moment:
                position += 1
            if position:
                event = events[position - 1]
                if moment - event <= cast(timedelta, max_age):
                    point = _point(moment, event, *chosen[event])
        points.append(point)
        moment += step
    run, quality, note = _grade(
        points,
        cutoff=cutoff,
        step=step,
        required=required,
        stale_after=stale_after,
        conflicts=len(conflicting) + ambiguous,
    )
    series = SeriesId(
        venue=instrument.venue,
        market=instrument.market,
        instrument=instrument.symbol,
        source=_SOURCE[metric],
        dataset=f"{metric}:{resolution or mode}",
        version="1",
        unit=_unit(metric, instrument.base_asset, instrument.quote_asset),
    )
    return MetricWindow(
        series=series,
        metric=metric,
        mode=mode,
        step=step,
        as_of=cutoff,
        points=run,
        quality=quality,
        note=note,
        missing=sum(1 for point in points if point is None),
        duplicates=duplicates,
        conflicts=len(conflicting) + ambiguous,
    )


def _point(
    moment: datetime, event: datetime, value: Decimal, row: FuturesObservation
) -> MetricPoint:
    committed = cast(datetime, row.committed_at)
    return MetricPoint(
        at=moment,
        value=value,
        event_at=event,
        available_at=max(committed, moment),
        reference=f"{row.resource}:{cast(datetime, row.event_at).isoformat()}:"
        f"{committed.isoformat()}",
    )


@dataclass(frozen=True, slots=True)
class LiquidationBucket:
    """Observed force orders in ``[open_at, end_at)``; SELL orders close longs."""

    open_at: datetime
    end_at: datetime
    available_at: datetime
    long_base: Decimal
    short_base: Decimal
    count: int
    references: tuple[str, ...]


@dataclass(frozen=True, slots=True)
class LiquidationWindow:
    series: SeriesId
    step: timedelta
    as_of: datetime
    buckets: tuple[LiquidationBucket, ...]
    quality: EvidenceQuality
    note: str
    missing: int
    duplicates: int

    @property
    def last_end(self) -> datetime:
        return self.buckets[-1].end_at

    @property
    def has_data(self) -> bool:
        return bool(self.buckets)

    def evidence_input(self) -> EvidenceInput:
        return EvidenceInput(
            series=self.series,
            step=self.step,
            window_start=self.buckets[0].open_at,
            window_end=self.buckets[-1].end_at,
            available_at=max(bucket.available_at for bucket in self.buckets),
            count=len(self.buckets),
        )

    def references(self) -> tuple[str, ...]:
        refs = [
            f"liquidations:{self.series.instrument}:{self.buckets[0].open_at.isoformat()}/"
            f"{self.buckets[-1].end_at.isoformat()}@{self.as_of.isoformat()}"
        ]
        refs.extend(ref for bucket in self.buckets for ref in bucket.references)
        return tuple(dict.fromkeys(refs))


def stream_coverage(
    observations: Iterable[FuturesObservation],
    *,
    resource: str,
    as_of: datetime,
    max_gap: timedelta,
    lag: timedelta,
) -> tuple[tuple[datetime, datetime, datetime], ...]:
    """Intervals ``(start, end, known_at)`` a combined stream was demonstrably delivering.

    The force-order stream shares one connection with ``resource`` (the 1 s mark
    price feed). Consecutive committed events no further apart than ``max_gap`` form
    an interval; its end is pulled back by ``lag``, the publication delay a
    liquidation may still be in flight. Intervals say nothing about events the
    venue did not publish: the force-order feed itself is a sampled snapshot.
    ``known_at`` is the commit of the last event of the interval, the receipt that
    proves the coverage up to ``end``; buckets inside it are not known earlier.
    """

    cutoff = _STAMP.validate_python(as_of)
    if max_gap <= timedelta(0) or lag < timedelta(0):
        raise ValueError("positive gap and nonnegative lag required")
    receipts: dict[datetime, datetime] = {}
    for row in observations:
        if (
            row.resource == resource
            and row.event_at is not None
            and row.temporal_status == "qualified"
            and row.committed_at is not None
            and row.committed_at <= cutoff
        ):
            old = receipts.get(row.event_at)
            receipts[row.event_at] = row.committed_at if old is None else min(old, row.committed_at)
    events = sorted(receipts)
    intervals: list[tuple[datetime, datetime]] = []
    first = previous = None
    for event in events:
        if previous is not None and event - previous > max_gap:
            intervals.append((cast(datetime, first), previous))
            first = None
        first = event if first is None else first
        previous = event
    if first is not None and previous is not None:
        intervals.append((first, previous))
    return tuple(
        (left, right - lag, max(receipts[e] for e in events if left <= e <= right))
        for left, right in intervals
        if right - lag > left
    )


def liquidation_window(
    observations: Iterable[FuturesObservation],
    *,
    instrument: str,
    start: datetime,
    step: timedelta,
    as_of: datetime,
    coverage: Sequence[tuple[datetime, datetime, datetime]],
    required: int,
    stale_after: int = 2,
) -> LiquidationWindow:
    """Bucket observed liquidations; uncovered buckets are missing, not zero.

    ``coverage`` holds ``(start, end, known_at)`` intervals (see ``stream_coverage``);
    a bucket is available no earlier than the receipt proving its coverage.
    """

    begin, cutoff = _validate_grid(start, step, as_of, required, stale_after)
    spans = tuple(tuple(_STAMP.validate_python(x) for x in span) for span in coverage)
    if any(len(span) != 3 or not span[0] < span[1] <= span[2] for span in spans):
        raise ValueError("coverage needs nonempty (start, end, known_at) with known_at >= end")
    spans = tuple(span for span in spans if span[2] <= cutoff)
    count = (cutoff - begin) // step
    seen: dict[tuple[datetime, tuple[object, ...]], FuturesObservation] = {}
    duplicates = 0
    for row in observations:
        if row.instrument.symbol != instrument or not isinstance(row.data, Liquidation):
            continue
        if row.committed_at is None or row.committed_at > cutoff or row.event_at is None:
            continue
        key = (row.event_at, tuple(row.data.model_dump().values()))
        old = seen.get(key)
        if old is not None:
            duplicates += 1
            if row.committed_at >= cast(datetime, old.committed_at):
                continue
        seen[key] = row
    buckets: list[LiquidationBucket | None] = []
    for index in range(count):
        open_at, end_at = begin + index * step, begin + (index + 1) * step
        proofs = [known for left, right, known in spans if left <= open_at and end_at <= right]
        if not proofs:
            buckets.append(None)
            continue
        rows = sorted(
            (row for row in seen.values() if open_at <= cast(datetime, row.event_at) < end_at),
            key=lambda row: (row.event_at, row.committed_at),
        )
        data = [cast(Liquidation, row.data) for row in rows]
        buckets.append(
            LiquidationBucket(
                open_at=open_at,
                end_at=end_at,
                available_at=max(
                    [end_at, min(proofs), *(cast(datetime, row.committed_at) for row in rows)]
                ),
                long_base=sum((d.filled_base for d in data if d.order_side == "SELL"), Decimal(0)),
                short_base=sum((d.filled_base for d in data if d.order_side == "BUY"), Decimal(0)),
                count=len(rows),
                references=tuple(
                    f"{row.resource}:{cast(datetime, row.event_at).isoformat()}:"
                    f"{cast(datetime, row.committed_at).isoformat()}"
                    for row in rows
                ),
            )
        )
    run, cut = _run(buckets)
    quality: EvidenceQuality
    if not run:
        quality, note = "unavailable", "no covered liquidation bucket at the cutoff"
    elif cutoff >= run[-1].end_at + step * stale_after:
        quality, note = "stale", "the last covered bucket is stale"
    elif len(run) < required:
        quality = "gap" if cut else "warm_up"
        note = f"{len(run)} covered buckets, {required} required"
    else:
        quality, note = "valid", ""
    series = SeriesId(
        venue="binance",
        market="usd-m-futures",
        instrument=instrument,
        source=LIQUIDATION_SOURCE,
        dataset="liquidation-sampled-buckets",
        version="1",
        unit="base",
    )
    return LiquidationWindow(
        series=series,
        step=step,
        as_of=cutoff,
        buckets=run,
        quality=quality,
        note=note,
        missing=sum(1 for bucket in buckets if bucket is None),
        duplicates=duplicates,
    )
