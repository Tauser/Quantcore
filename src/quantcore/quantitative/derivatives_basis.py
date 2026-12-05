"""Compare explicitly identified prices without joining to the future."""

from datetime import datetime, timedelta
from decimal import Decimal

from pydantic import TypeAdapter

from quantcore.domain.futures import FuturesContract
from quantcore.domain.ohlcv import ExactDecimal, UTCTimestamp
from quantcore.quantitative.contracts import Sample, SeriesId
from quantcore.quantitative.metrics import _decimal, _fraction, calculate

_STAMP = TypeAdapter[datetime](UTCTimestamp)


class PriceBasis(FuturesContract):
    numerator: SeriesId
    denominator: SeriesId
    as_of: UTCTimestamp
    available_at: UTCTimestamp
    event_at: UTCTimestamp
    absolute: ExactDecimal
    percent: ExactDecimal
    bps: ExactDecimal
    references: tuple[str, str]


class BasisStatistics(FuturesContract):
    points: tuple[PriceBasis, ...]
    mean_absolute: ExactDecimal
    std_absolute: ExactDecimal
    change_absolute: ExactDecimal | None
    zscore: ExactDecimal | None
    percentile: ExactDecimal


def basis_statistics(points: tuple[PriceBasis, ...], *, percentile: Decimal) -> BasisStatistics:
    if not points:
        raise ValueError("at least one basis observation is required")
    first = points[0]
    if any(
        point.numerator != first.numerator
        or point.denominator != first.denominator
        or point.as_of != first.as_of
        for point in points
    ) or any(
        right.event_at <= left.event_at for left, right in zip(points, points[1:], strict=False)
    ):
        raise ValueError("basis observations must be ordered and share series and cutoff")
    values = tuple(point.absolute for point in points)
    try:
        zscore = calculate("zscore", values)
    except ValueError:
        zscore = None
    return BasisStatistics(
        points=points,
        mean_absolute=calculate("mean", values),
        std_absolute=calculate("std_population", values),
        change_absolute=_decimal(_fraction(values[-1]) - _fraction(values[-2]))
        if len(values) > 1
        else None,
        zscore=zscore,
        percentile=calculate("percentile", values, percentile=percentile),
    )


def price_basis(
    numerator: SeriesId,
    denominator: SeriesId,
    first: Sample,
    second: Sample,
    *,
    as_of: datetime,
    tolerance: timedelta,
) -> PriceBasis:
    cutoff = _STAMP.validate_python(as_of)
    if numerator.instrument != denominator.instrument or numerator.unit != denominator.unit:
        raise ValueError("basis inputs require matching instrument and quote units")
    if (
        tolerance < timedelta(0)
        or first.quality != "valid"
        or second.quality != "valid"
        or first.value is None
        or second.value is None
        or first.value <= 0
        or second.value <= 0
        or second.end_at > first.end_at
        or first.end_at - second.end_at > tolerance
        or first.available_at > cutoff
        or second.available_at > cutoff
    ):
        raise ValueError("invalid, unavailable or forward-aligned basis inputs")
    delta = _fraction(first.value) - _fraction(second.value)
    relative = delta / _fraction(second.value)
    return PriceBasis(
        numerator=numerator,
        denominator=denominator,
        as_of=cutoff,
        available_at=max(first.available_at, second.available_at),
        event_at=first.end_at,
        absolute=_decimal(delta),
        percent=_decimal(100 * relative),
        bps=_decimal(10000 * relative),
        references=(first.reference, second.reference),
    )
