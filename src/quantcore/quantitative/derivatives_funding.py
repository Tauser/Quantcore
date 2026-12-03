"""Point-in-time statistics for one funding population."""

from collections.abc import Iterable
from datetime import datetime
from decimal import Decimal
from fractions import Fraction
from typing import Literal, cast

from pydantic import TypeAdapter

from quantcore.domain.futures import FundingRate, FuturesContract, FuturesObservation
from quantcore.domain.ohlcv import ExactDecimal, UTCTimestamp
from quantcore.quantitative.metrics import _decimal, _fraction, calculate

_STAMP = TypeAdapter[datetime](UTCTimestamp)


class FundingMetrics(FuturesContract):
    instrument: str
    state: Literal["announced", "applied"]
    rate_type: Literal["Regular", "Special"] | None
    as_of: UTCTimestamp
    effective_at: UTCTimestamp
    available_at: UTCTimestamp
    count: int
    rate: ExactDecimal
    delta: ExactDecimal | None
    mean: ExactDecimal
    std_population: ExactDecimal
    zscore: ExactDecimal | None
    percentile: ExactDecimal
    consecutive_sign: int
    cumulative_applied: ExactDecimal | None
    references: tuple[str, ...]


def funding_metrics(
    observations: Iterable[FuturesObservation], *, as_of: datetime, percentile: Decimal
) -> FundingMetrics:
    """Select durable values of one population. Announcements are keyed by event time."""
    cutoff = _STAMP.validate_python(as_of)
    rows = tuple(observations)
    if not rows or any(not isinstance(row.data, FundingRate) for row in rows):
        raise ValueError("funding observations are required")
    first = cast(FundingRate, rows[0].data)
    identity = (rows[0].instrument, first.state, first.rate_type)
    visible: dict[datetime, FuturesObservation] = {}
    for row in rows:
        data = cast(FundingRate, row.data)
        if (row.instrument, data.state, data.rate_type) != identity:
            raise ValueError("funding series cannot mix instruments, states or rate types")
        if row.committed_at is None or row.committed_at > cutoff:
            continue
        event = row.event_at
        if event is None or event > cutoff:
            raise ValueError("invalid funding event timestamp")
        key = data.effective_at if data.state == "applied" else event
        old = visible.get(key)
        if old is not None and old.data != row.data:
            raise ValueError("conflicting funding values at the cutoff")
        if old is None or row.committed_at < cast(datetime, old.committed_at):
            visible[key] = row
    ordered = [visible[key] for key in sorted(visible)]
    if not ordered:
        raise ValueError("no qualified funding at the cutoff")
    values = tuple(cast(FundingRate, row.data).rate for row in ordered)
    current = values[-1]
    sign = (current > 0) - (current < 0)
    persistence = 0
    for value in reversed(values):
        if (value > 0) - (value < 0) != sign:
            break
        persistence += 1
    try:
        zscore = calculate("zscore", values)
    except ValueError:
        zscore = None
    return FundingMetrics(
        instrument=ordered[-1].instrument.symbol,
        state=first.state,
        rate_type=first.rate_type,
        as_of=cutoff,
        effective_at=cast(FundingRate, ordered[-1].data).effective_at,
        available_at=max(cast(datetime, row.committed_at) for row in ordered),
        count=len(values),
        rate=current,
        delta=_decimal(_fraction(current) - _fraction(values[-2])) if len(values) > 1 else None,
        mean=calculate("mean", values),
        std_population=calculate("std_population", values),
        zscore=zscore,
        percentile=calculate("percentile", values, percentile=percentile),
        consecutive_sign=persistence,
        cumulative_applied=_decimal(sum(map(_fraction, values), Fraction(0)))
        if first.state == "applied"
        else None,
        references=tuple(
            f"{row.resource}:{cast(datetime, row.event_at).isoformat()}:"
            f"{cast(datetime, row.committed_at).isoformat()}"
            for row in ordered
        ),
    )
