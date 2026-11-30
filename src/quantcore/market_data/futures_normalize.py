"""Normalize Binance USD-M public data without adjusting wall-clock timestamps."""

from datetime import datetime
from typing import Literal

from quantcore.domain.futures import (
    FuturesCandle,
    FuturesData,
    FuturesObservation,
    PerpetualInstrument,
)
from quantcore.market_data.binance import MILLISECOND, BinanceDataError, _utc_ms
from quantcore.market_data.clock import ClockMonitor


def wire_object(value: object) -> dict[str, object]:
    if not isinstance(value, dict):
        raise BinanceDataError("expected Binance USD-M object")
    return value


def wire_rows(value: object) -> list[object]:
    if not isinstance(value, list):
        raise BinanceDataError("expected Binance USD-M array")
    return value


def candle(
    row: list[object],
    interval: object,
    *,
    final: object,
) -> FuturesCandle:
    if len(row) not in (8, 11):
        raise BinanceDataError("invalid Binance USD-M candle row")
    return FuturesCandle.model_validate(
        {
            "interval": interval,
            "open_at": _utc_ms(row[0]),
            "open": row[1],
            "high": row[2],
            "low": row[3],
            "close": row[4],
            "base_volume": row[5],
            "end_at": _utc_ms(row[6]) + MILLISECOND,
            "quote_volume": row[7],
            "final": final,
            "schema_version": 2 if len(row) == 11 else 1,
            "statistics": {
                "quote_volume": row[7],
                "trade_count": row[8],
                "taker_buy_base_volume": row[9],
                "taker_buy_quote_volume": row[10],
            }
            if len(row) == 11
            else None,
        }
    )


def observation(
    instrument: PerpetualInstrument,
    data: FuturesData,
    transport: Literal["rest", "websocket"],
    resource: str,
    collected: datetime,
    clock: ClockMonitor,
    generation: int | None,
    *,
    event: datetime | None = None,
    published: datetime | None = None,
) -> FuturesObservation:
    processed, tick = clock.read()
    row = FuturesObservation(
        instrument=instrument,
        resource=resource,
        transport=transport,
        event_at=event,
        published_at=published,
        collected_at=collected,
        processed_at=processed,
        temporal_status="clock_unqualified",
        available_at=None,
        data=data,
    )
    released, release_tick = clock.read()
    if released < processed or not row.chronological:
        qualification = "inconsistent_order"
    elif isinstance(data, FuturesCandle) and not data.final:
        qualification = "provisional"
    elif (
        generation != clock.generation
        or clock.status(tick).health != "healthy"
        or clock.status(release_tick).health != "healthy"
    ):
        qualification = "clock_unqualified"
    else:
        qualification = "qualified"
    return FuturesObservation.model_validate(
        {
            **row.model_dump(),
            "temporal_status": qualification,
            "available_at": released if qualification == "qualified" else None,
        }
    )
