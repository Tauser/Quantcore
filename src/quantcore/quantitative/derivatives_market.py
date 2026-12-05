"""Derivatives price and open-interest comparisons on durable observations."""

from datetime import datetime, timedelta
from decimal import Decimal

from pydantic import TypeAdapter

from quantcore.domain.futures import (
    FuturesContract,
    FuturesObservation,
    IndexPrice,
    MarkPrice,
    OpenInterest,
)
from quantcore.domain.ohlcv import ExactDecimal, UTCTimestamp
from quantcore.quantitative.metrics import _decimal, _fraction

_STAMP = TypeAdapter[datetime](UTCTimestamp)


class OpenInterestNotional(FuturesContract):
    instrument: str
    as_of: UTCTimestamp
    oi_event_at: UTCTimestamp
    price_event_at: UTCTimestamp
    available_at: UTCTimestamp
    base_quantity: ExactDecimal
    published_quote_notional: ExactDecimal | None
    derived_quote_notional: ExactDecimal
    price_kind: str
    references: tuple[str, str]


def open_interest_notional(
    oi: FuturesObservation, price: FuturesObservation, *, as_of: datetime, tolerance: timedelta
) -> OpenInterestNotional:
    cutoff = _STAMP.validate_python(as_of)
    if not isinstance(oi.data, OpenInterest) or not isinstance(price.data, (MarkPrice, IndexPrice)):
        raise ValueError("open interest and mark/index observations are required")
    if (
        oi.instrument != price.instrument
        or oi.event_at is None
        or price.event_at is None
        or oi.committed_at is None
        or price.committed_at is None
        or oi.committed_at > cutoff
        or price.committed_at > cutoff
        or tolerance < timedelta(0)
        or price.event_at > oi.event_at
        or oi.event_at - price.event_at > tolerance
    ):
        raise ValueError("open interest and price are unavailable, mismatched or forward-aligned")
    return OpenInterestNotional(
        instrument=oi.instrument.symbol,
        as_of=cutoff,
        oi_event_at=oi.event_at,
        price_event_at=price.event_at,
        available_at=max(oi.committed_at, price.committed_at),
        base_quantity=oi.data.base_quantity,
        published_quote_notional=oi.data.quote_notional,
        derived_quote_notional=_decimal(
            _fraction(oi.data.base_quantity) * _fraction(price.data.price)
        ),
        price_kind=price.data.kind,
        references=(
            f"{oi.resource}:{oi.event_at.isoformat()}:{oi.committed_at.isoformat()}",
            f"{price.resource}:{price.event_at.isoformat()}:{price.committed_at.isoformat()}",
        ),
    )


def volume_over_open_interest(quote_volume: Decimal, quote_notional: Decimal) -> Decimal | None:
    volume, notional = _fraction(quote_volume), _fraction(quote_notional)
    if volume < 0 or notional < 0:
        raise ValueError("volume and open interest notional must be nonnegative")
    return _decimal(volume / notional) if notional else None
