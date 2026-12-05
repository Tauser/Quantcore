"""Open interest statistics on one explicitly qualified observation series."""

from collections.abc import Iterable
from datetime import datetime
from decimal import Decimal
from typing import cast

from pydantic import TypeAdapter

from quantcore.domain.futures import FuturesContract, FuturesObservation, OpenInterest
from quantcore.domain.ohlcv import ExactDecimal, UTCTimestamp
from quantcore.quantitative.metrics import _decimal, _fraction, calculate

_STAMP = TypeAdapter[datetime](UTCTimestamp)


class OpenInterestMetrics(FuturesContract):
    instrument: str
    period: str | None
    as_of: UTCTimestamp
    observed_at: UTCTimestamp
    available_at: UTCTimestamp
    observations: int
    base_quantity: ExactDecimal
    published_quote_notional: ExactDecimal | None
    change_base: ExactDecimal | None
    change_percent: ExactDecimal | None
    cumulative_change_base: ExactDecimal
    mean_base: ExactDecimal
    zscore: ExactDecimal | None
    percentile: ExactDecimal
    references: tuple[str, ...]


def open_interest_metrics(
    observations: Iterable[FuturesObservation], *, as_of: datetime, percentile: Decimal
) -> OpenInterestMetrics:
    """Use one instrument, source period and visible qualified revision per timestamp."""
    cutoff = _STAMP.validate_python(as_of)
    rows = tuple(observations)
    if not rows:
        raise ValueError("open interest observations are required")
    if any(not isinstance(row.data, OpenInterest) for row in rows):
        raise ValueError("open interest series cannot mix data kinds")
    identity = (rows[0].instrument, cast(OpenInterest, rows[0].data).period)
    if any((row.instrument, cast(OpenInterest, row.data).period) != identity for row in rows):
        raise ValueError("open interest series cannot mix instruments or periods")
    visible: dict[datetime, FuturesObservation] = {}
    for row in rows:
        if row.committed_at is None or row.committed_at > cutoff:
            continue
        if row.event_at is None or row.event_at > cutoff:
            raise ValueError("invalid event timestamp")
        previous = visible.get(row.event_at)
        if previous is not None and previous.data != row.data:
            raise ValueError("conflicting open interest values at the cutoff")
        if previous is None or row.committed_at < cast(datetime, previous.committed_at):
            visible[row.event_at] = row
    ordered = [visible[key] for key in sorted(visible)]
    if not ordered:
        raise ValueError("no qualified open interest at the cutoff")
    values = tuple(cast(OpenInterest, row.data).base_quantity for row in ordered)
    latest = ordered[-1]
    data = cast(OpenInterest, latest.data)
    difference = _fraction(values[-1]) - _fraction(values[-2]) if len(values) > 1 else None
    previous_value = _fraction(values[-2]) if len(values) > 1 else None
    try:
        zscore = calculate("zscore", values)
    except ValueError:
        zscore = None
    return OpenInterestMetrics(
        instrument=latest.instrument.symbol,
        period=data.period,
        as_of=cutoff,
        observed_at=cast(datetime, latest.event_at),
        available_at=max(cast(datetime, row.committed_at) for row in ordered),
        observations=len(ordered),
        base_quantity=values[-1],
        published_quote_notional=data.quote_notional,
        change_base=_decimal(difference) if difference is not None else None,
        change_percent=_decimal(100 * difference / previous_value)
        if difference is not None and previous_value
        else None,
        cumulative_change_base=_decimal(_fraction(values[-1]) - _fraction(values[0])),
        mean_base=calculate("mean", values),
        zscore=zscore,
        percentile=calculate("percentile", values, percentile=percentile),
        references=tuple(
            f"{row.resource}:{cast(datetime, row.event_at).isoformat()}:"
            f"{cast(datetime, row.committed_at).isoformat()}"
            for row in ordered
        ),
    )
