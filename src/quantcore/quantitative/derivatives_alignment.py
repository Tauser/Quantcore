"""Causal funding settlement matching with explicit annualization assumptions."""

from collections.abc import Iterable
from datetime import datetime, timedelta
from decimal import Decimal
from typing import cast

from pydantic import TypeAdapter

from quantcore.domain.futures import FundingRate, FuturesContract, FuturesObservation
from quantcore.domain.ohlcv import ExactDecimal, UTCTimestamp
from quantcore.quantitative.metrics import _decimal, _fraction

_STAMP = TypeAdapter[datetime](UTCTimestamp)


class FundingComparison(FuturesContract):
    instrument: str
    effective_at: UTCTimestamp
    as_of: UTCTimestamp
    announced_at: UTCTimestamp
    available_at: UTCTimestamp
    announced_rate: ExactDecimal
    applied_rate: ExactDecimal
    difference: ExactDecimal
    announcement_reference: str
    settlement_reference: str


class FundingAnnualization(FuturesContract):
    rate: ExactDecimal
    interval: timedelta
    year: timedelta
    indicative_simple: ExactDecimal
    reference: str


def match_funding(
    observations: Iterable[FuturesObservation], *, as_of: datetime, effective_at: datetime
) -> FundingComparison:
    """Match the latest announcement known before settlement to one observed settlement."""
    cutoff, effective = _STAMP.validate_python(as_of), _STAMP.validate_python(effective_at)
    rows = tuple(observations)
    if not rows or any(not isinstance(row.data, FundingRate) for row in rows):
        raise ValueError("funding observations are required")
    instrument = rows[0].instrument
    if any(row.instrument != instrument for row in rows):
        raise ValueError("funding observations must have one instrument")
    eligible = [
        row
        for row in rows
        if row.committed_at is not None
        and row.committed_at <= cutoff
        and cast(FundingRate, row.data).effective_at == effective
    ]
    applied = [row for row in eligible if cast(FundingRate, row.data).state == "applied"]
    announced = [
        row
        for row in eligible
        if cast(FundingRate, row.data).state == "announced"
        and row.event_at is not None
        and row.event_at < effective
        and cast(datetime, row.committed_at) <= effective
    ]
    if not announced or not applied:
        raise ValueError("matching settlement and pre-settlement announcement are required")
    # Different settlement types represent different populations and cannot be merged.
    if len({row.data.model_dump_json() for row in applied}) != 1:
        raise ValueError("ambiguous or conflicting settlements")
    event = max(cast(datetime, row.event_at) for row in announced)
    latest = [row for row in announced if row.event_at == event]
    if len({cast(FundingRate, row.data).rate for row in latest}) != 1:
        raise ValueError("conflicting announcements")
    announcement = min(latest, key=lambda row: cast(datetime, row.committed_at))
    settlement = min(applied, key=lambda row: cast(datetime, row.committed_at))
    before, after = cast(FundingRate, announcement.data), cast(FundingRate, settlement.data)
    return FundingComparison(
        instrument=instrument.symbol,
        effective_at=effective,
        as_of=cutoff,
        announced_at=event,
        available_at=max(
            cast(datetime, announcement.committed_at), cast(datetime, settlement.committed_at)
        ),
        announced_rate=before.rate,
        applied_rate=after.rate,
        difference=_decimal(_fraction(after.rate) - _fraction(before.rate)),
        announcement_reference=(
            f"{announcement.resource}:{event.isoformat()}:"
            f"{cast(datetime, announcement.committed_at).isoformat()}"
        ),
        settlement_reference=(
            f"{settlement.resource}:{effective.isoformat()}:"
            f"{cast(datetime, settlement.committed_at).isoformat()}"
        ),
    )


def indicative_annualized_rate(rate: Decimal, *, interval: timedelta, year: timedelta) -> Decimal:
    """Simple annualization; interval and calendar are explicit assumptions."""
    if interval <= timedelta(0) or year <= timedelta(0):
        raise ValueError("funding interval and calendar year must be positive")
    periods = year // timedelta(microseconds=1)
    duration = interval // timedelta(microseconds=1)
    return _decimal(_fraction(rate) * periods / duration)


def annualize_funding_observations(
    observations: tuple[FuturesObservation, ...],
    *,
    as_of: datetime,
    intervals: tuple[timedelta, ...],
    year: timedelta,
) -> tuple[FundingAnnualization, ...]:
    """Use a separately supplied settlement interval for each visible observation."""
    cutoff = _STAMP.validate_python(as_of)
    if not observations or len(observations) != len(intervals):
        raise ValueError("each funding observation requires an explicit interval")
    identity = observations[0].instrument
    result = []
    for row, interval in zip(observations, intervals, strict=True):
        if (
            row.instrument != identity
            or not isinstance(row.data, FundingRate)
            or row.committed_at is None
            or row.committed_at > cutoff
            or row.event_at is None
        ):
            raise ValueError("funding observation must be qualified and match the instrument")
        result.append(
            FundingAnnualization(
                rate=row.data.rate,
                interval=interval,
                year=year,
                indicative_simple=indicative_annualized_rate(
                    row.data.rate, interval=interval, year=year
                ),
                reference=f"{row.resource}:{row.event_at.isoformat()}:{row.committed_at.isoformat()}",
            )
        )
    return tuple(result)
