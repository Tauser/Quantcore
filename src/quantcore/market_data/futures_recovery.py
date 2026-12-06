"""Recover final USD-M candles through the shared coverage checkpoint."""

from asyncio import Lock
from datetime import datetime, timedelta
from functools import partial

from quantcore.domain.futures import CandleInterval, FuturesCandle, PerpetualInstrument, candle_end
from quantcore.market_data.binance import EPOCH
from quantcore.market_data.binance_futures import KLINE_SETTLEMENT, KLINES, BinanceFuturesClient
from quantcore.market_data.clock import ClockMonitor
from quantcore.market_data.futures_sqlite import SQLiteFuturesStore
from quantcore.market_data.persistence import write_with_retry
from quantcore.market_data.streaming import _storage_call


def candle_floor(stamp: datetime, interval: CandleInterval) -> datetime:
    if interval == "1M":
        return stamp.replace(day=1, hour=0, minute=0, second=0, microsecond=0)
    anchor = EPOCH + timedelta(days=4) if interval == "1w" else EPOCH
    length = candle_end(anchor, interval) - anchor
    return anchor + ((stamp - anchor) // length) * length


async def recover_final_candles(
    client: BinanceFuturesClient,
    store: SQLiteFuturesStore,
    instrument: PerpetualInstrument,
    interval: CandleInterval,
    clock: ClockMonitor,
    *,
    until: datetime,
    writer: Lock,
) -> tuple[int, int, int]:
    series = ("binance", "usd-m-futures", instrument.symbol, interval)
    # REST withholds candles closed less than KLINE_SETTLEMENT ago; stop before them.
    boundary = candle_floor(until - KLINE_SETTLEMENT, interval)
    start = await _storage_call(store.checkpoint, series)
    if start is None:
        start = await _storage_call(store.latest_futures_final, instrument.symbol, interval)
        start = (
            start
            if start is not None
            else candle_floor(boundary - timedelta(microseconds=1), interval)
        )
        async with writer:
            await write_with_retry(store.initialize_checkpoint, series, start)
        start = await _storage_call(store.checkpoint, series)
    if start is None:
        raise RuntimeError("USD-M candle checkpoint was not initialized")

    # Bound each pass, including calendar-month candles, and retry older holes separately.
    end = start
    for _ in range(100):
        if end >= boundary:
            break
        end = candle_end(end, interval)
    gap = await _storage_call(
        store.due_gap, series, until - timedelta(minutes=5), observed_at=until
    )
    received, inserted, gaps = 0, 0, 0
    windows: list[tuple[datetime, datetime, datetime | None]] = [(start, end, None)]
    if gap is not None:
        windows.append(gap)
    for first, last, previous_check in windows:
        if first >= last or last > boundary:
            continue
        seen: set[datetime] = set()
        async for rows in client.history(KLINES, instrument, first, last, clock, interval=interval):
            received += len(rows)
            generation = clock.qualified_generation()
            async with writer:
                inserted += await write_with_retry(
                    store.write_futures, rows, release=partial(clock_release, clock, generation)
                )
            seen.update(row.data.open_at for row in rows if isinstance(row.data, FuturesCandle))
        expected = first
        missing: list[tuple[datetime, datetime]] = []
        while expected < last:
            following = candle_end(expected, interval)
            if expected not in seen:
                if missing and missing[-1][1] == expected:
                    missing[-1] = (missing[-1][0], following)
                else:
                    missing.append((expected, following))
            expected = following
        gaps += len(missing)
        async with writer:
            await write_with_retry(
                store.record_coverage,
                series,
                first,
                last,
                missing,
                until,
                previous_check=previous_check,
            )
    return received, inserted, gaps


def clock_release(clock: ClockMonitor, generation: int | None) -> datetime | None:
    stamp, tick = clock.read()
    if generation == clock.generation and clock.status(tick).health == "healthy":
        return stamp
    return None
