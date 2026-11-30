"""Historical ingestion with a fixed collection cutoff and coverage reporting."""

from asyncio import to_thread
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from time import monotonic

from pydantic import TypeAdapter

from quantcore.domain.ohlcv import UTCTimestamp
from quantcore.market_data.binance import EPOCH, MILLISECOND, BinanceSpotClient, SpotInterval
from quantcore.market_data.clock import ClockMonitor, ClockOptions
from quantcore.market_data.sqlite import SQLiteCandleStore, StoreWrite

_TIMESTAMP: TypeAdapter[datetime] = TypeAdapter(UTCTimestamp)


@dataclass(frozen=True)
class CandleGap:
    start: datetime
    end: datetime
    missing_candles: int


@dataclass(frozen=True)
class CollectionReport:
    symbol: str
    timeframe: str
    as_of: datetime
    exchange_time: datetime
    pages: int
    candles: int
    partial_candles: int
    duplicates_in_response: int
    persistence: StoreWrite
    gaps: tuple[CandleGap, ...]
    latest_final_end: datetime | None
    stale: bool | None


def _ceil_ms(timestamp: datetime) -> int:
    whole_ms, remainder = divmod(timestamp - EPOCH, MILLISECOND)
    return whole_ms + bool(remainder)


def _gap(start_ms: int, end_ms: int, duration_ms: int) -> CandleGap:
    return CandleGap(
        EPOCH + timedelta(milliseconds=start_ms),
        EPOCH + timedelta(milliseconds=end_ms),
        (end_ms - start_ms) // duration_ms,
    )


async def collect_candles(
    client: BinanceSpotClient,
    store: SQLiteCandleStore,
    symbol: str,
    timeframe: str,
    start: datetime,
    end: datetime,
    *,
    page_size: int = 1000,
) -> CollectionReport:
    """Collect opens in `[start, end)`, committing and validating one page at a time."""
    start, end = _TIMESTAMP.validate_python(start), _TIMESTAMP.validate_python(end)
    if not EPOCH <= start < end:
        raise ValueError("expected a nonempty UTC range starting at or after the Unix epoch")
    if type(page_size) is not int or not 1 <= page_size <= 1000:
        raise ValueError("page size must be between 1 and 1000")
    interval = SpotInterval.parse(timeframe)
    instrument = await client.resolve_symbol(symbol)
    canonical = instrument.canonical_symbol
    assert canonical is not None
    clock = ClockMonitor(ClockOptions(), lambda: datetime.now(UTC), monotonic)
    clock.read()
    reading = await client.server_clock_reading()
    _, tick = clock.read()
    clock.observe(reading.exchange_at, reading.received_at, reading.request_rtt_ms, tick)
    exchange_time = reading.exchange_at
    as_of = min(exchange_time, datetime.now(UTC))
    as_of_ms = (as_of - EPOCH) // MILLISECOND
    duration = interval.duration_ms
    cursor = interval.ceil(_ceil_ms(start))
    stop = min(_ceil_ms(end), as_of_ms + 1)
    last_expected_open = min(interval.floor(stop - 1), interval.floor(as_of_ms) - duration)
    final_cursor = cursor
    expects_final = cursor <= last_expected_open
    latest_final_end: datetime | None = None
    gaps: list[CandleGap] = []
    pages = candles = partial = duplicates = inserted = updated = unchanged = 0

    while cursor < stop:
        generation = clock.qualified_generation()
        page_stop = min(stop, cursor + page_size * duration)
        page = await client.kline_page(
            instrument, interval, start_ms=cursor, stop_ms=page_stop, limit=page_size, as_of=as_of
        )
        processed, tick = clock.read()
        qualified = generation == clock.generation and clock.status(tick).health == "healthy"
        rows = tuple(
            row.model_copy(update={"clock_qualified": True, "available_at": processed})
            if qualified
            else row
            for row in page.candles
        )
        outcome = await to_thread(store.write_page, rows)
        committed, tick = clock.read()
        if qualified and generation == clock.generation and clock.status(tick).health == "healthy":
            await to_thread(store.certify_candles, rows, committed)
        inserted += outcome.inserted
        updated += outcome.updated
        unchanged += outcome.unchanged
        pages += 1
        candles += len(page.candles)
        duplicates += page.duplicates
        for candle in page.candles:
            if not candle.is_final:
                partial += 1
                continue
            opening = (candle.key.open_time - EPOCH) // MILLISECOND
            if final_cursor < opening:
                gaps.append(_gap(final_cursor, opening, duration))
            final_cursor = opening + duration
            latest_final_end = candle.end_time
        cursor = page_stop

    stale = final_cursor <= last_expected_open if expects_final else None
    if stale:
        gaps.append(_gap(final_cursor, last_expected_open + duration, duration))
    return CollectionReport(
        canonical,
        interval.name,
        as_of,
        exchange_time,
        pages,
        candles,
        partial,
        duplicates,
        StoreWrite(inserted, updated, unchanged),
        tuple(gaps),
        latest_final_end,
        stale,
    )
