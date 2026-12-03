"""Point-in-time metrics for one published long/short population."""

from collections.abc import Iterable
from datetime import datetime
from decimal import Decimal
from typing import cast

from pydantic import TypeAdapter

from quantcore.domain.futures import FuturesContract, FuturesObservation, LongShortRatio
from quantcore.domain.ohlcv import ExactDecimal, UTCTimestamp
from quantcore.quantitative.metrics import _decimal, _fraction, calculate

_STAMP = TypeAdapter[datetime](UTCTimestamp)


class RatioMetrics(FuturesContract):
    instrument: str
    population: str
    period: str
    as_of: UTCTimestamp
    event_at: UTCTimestamp
    available_at: UTCTimestamp
    count: int
    ratio: ExactDecimal
    long_fraction: ExactDecimal
    short_fraction: ExactDecimal
    fraction_difference: ExactDecimal
    delta: ExactDecimal | None
    delta_percent: ExactDecimal | None
    mean: ExactDecimal
    zscore: ExactDecimal | None
    percentile: ExactDecimal
    references: tuple[str, ...]


class PopulationDifference(FuturesContract):
    first: RatioMetrics
    second: RatioMetrics
    ratio_difference: ExactDecimal
    long_fraction_difference: ExactDecimal
    short_fraction_difference: ExactDecimal


def compare_populations(first: RatioMetrics, second: RatioMetrics) -> PopulationDifference:
    if (
        first.instrument != second.instrument
        or first.period != second.period
        or first.population == second.population
        or first.event_at != second.event_at
        or first.as_of != second.as_of
    ):
        raise ValueError(
            "population comparison requires matching instrument, period, event and cutoff"
        )
    return PopulationDifference(
        first=first,
        second=second,
        ratio_difference=_decimal(_fraction(first.ratio) - _fraction(second.ratio)),
        long_fraction_difference=_decimal(
            _fraction(first.long_fraction) - _fraction(second.long_fraction)
        ),
        short_fraction_difference=_decimal(
            _fraction(first.short_fraction) - _fraction(second.short_fraction)
        ),
    )


def ratio_metrics(
    observations: Iterable[FuturesObservation], *, as_of: datetime, percentile: Decimal
) -> RatioMetrics:
    cutoff = _STAMP.validate_python(as_of)
    rows = tuple(observations)
    if not rows or any(not isinstance(row.data, LongShortRatio) for row in rows):
        raise ValueError("long/short observations are required")
    first = cast(LongShortRatio, rows[0].data)
    identity = (rows[0].instrument, first.population, first.period)
    visible: dict[datetime, FuturesObservation] = {}
    for row in rows:
        data = cast(LongShortRatio, row.data)
        if (row.instrument, data.population, data.period) != identity:
            raise ValueError("long/short populations and periods cannot be mixed")
        if row.committed_at is None or row.committed_at > cutoff:
            continue
        if row.event_at is None or row.event_at > cutoff:
            raise ValueError("invalid ratio event timestamp")
        old = visible.get(row.event_at)
        if old is not None and old.data != data:
            raise ValueError("conflicting ratio values at cutoff")
        if old is None or row.committed_at < cast(datetime, old.committed_at):
            visible[row.event_at] = row
    ordered = [visible[key] for key in sorted(visible)]
    if not ordered:
        raise ValueError("no qualified ratio observations")
    values = tuple(cast(LongShortRatio, row.data).ratio for row in ordered)
    latest = ordered[-1]
    data = cast(LongShortRatio, latest.data)
    delta = _fraction(values[-1]) - _fraction(values[-2]) if len(values) > 1 else None
    previous = _fraction(values[-2]) if len(values) > 1 else None
    try:
        zscore = calculate("zscore", values)
    except ValueError:
        zscore = None
    return RatioMetrics(
        instrument=latest.instrument.symbol,
        population=data.population,
        period=data.period,
        as_of=cutoff,
        event_at=cast(datetime, latest.event_at),
        available_at=max(cast(datetime, row.committed_at) for row in ordered),
        count=len(values),
        ratio=data.ratio,
        long_fraction=data.long_fraction,
        short_fraction=data.short_fraction,
        fraction_difference=_decimal(
            _fraction(data.long_fraction) - _fraction(data.short_fraction)
        ),
        delta=_decimal(delta) if delta is not None else None,
        delta_percent=_decimal(100 * delta / previous) if delta is not None and previous else None,
        mean=calculate("mean", values),
        zscore=zscore,
        percentile=calculate("percentile", values, percentile=percentile),
        references=tuple(
            f"{row.resource}:{cast(datetime, row.event_at).isoformat()}:"
            f"{cast(datetime, row.committed_at).isoformat()}"
            for row in ordered
        ),
    )
