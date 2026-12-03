"""Descriptive relationships on explicitly paired, causally available samples."""

from datetime import datetime, timedelta

from pydantic import TypeAdapter

from quantcore.domain.futures import FuturesContract
from quantcore.domain.ohlcv import ExactDecimal, UTCTimestamp
from quantcore.quantitative.contracts import Sample, SeriesId
from quantcore.quantitative.metrics import calculate

_STAMP = TypeAdapter[datetime](UTCTimestamp)


class AlignedRelation(FuturesContract):
    left: SeriesId
    right: SeriesId
    as_of: UTCTimestamp
    available_at: UTCTimestamp
    pairs: int
    covariance_population: ExactDecimal
    pearson: ExactDecimal | None
    references: tuple[str, ...]


def correlate_aligned(
    left: SeriesId,
    right: SeriesId,
    pairs: tuple[tuple[Sample, Sample], ...],
    *,
    as_of: datetime,
    tolerance: timedelta,
) -> AlignedRelation:
    """Only explicitly paired samples. No forward match or silent missing-value fill."""
    cutoff = _STAMP.validate_python(as_of)
    if tolerance < timedelta(0) or not pairs:
        raise ValueError("nonnegative tolerance and at least one pair are required")
    first, second = [], []
    references: list[str] = []
    availability: list[datetime] = []
    last = None
    for a, b in pairs:
        if (
            a.quality != "valid"
            or b.quality != "valid"
            or a.value is None
            or b.value is None
            or a.available_at > cutoff
            or b.available_at > cutoff
            or b.end_at > a.end_at
            or a.end_at - b.end_at > tolerance
            or (last is not None and a.end_at <= last)
        ):
            raise ValueError("invalid, unavailable, unordered or forward-aligned samples")
        first.append(a.value)
        second.append(b.value)
        references.extend((a.reference, b.reference))
        availability.extend((a.available_at, b.available_at))
        last = a.end_at
    x, y = tuple(first), tuple(second)
    try:
        correlation = calculate("pearson", x, other=y)
    except ValueError:
        correlation = None
    return AlignedRelation(
        left=left,
        right=right,
        as_of=cutoff,
        available_at=max(availability),
        pairs=len(pairs),
        covariance_population=calculate("covariance_population", x, other=y),
        pearson=correlation,
        references=tuple(references),
    )
