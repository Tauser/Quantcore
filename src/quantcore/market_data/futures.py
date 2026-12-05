"""Public Binance USD-M Futures catalog, history and continuous collection CLI."""

import argparse
import asyncio
import json
import logging
import sqlite3
from dataclasses import asdict
from datetime import UTC, datetime, timedelta
from functools import partial
from pathlib import Path
from time import monotonic

from pydantic import TypeAdapter

from quantcore.domain.ohlcv import UTCTimestamp
from quantcore.market_data.binance import BinanceError
from quantcore.market_data.binance_futures import (
    FUNDING,
    INTERVAL,
    KLINES,
    OPEN_INTEREST_HISTORY,
    PERIOD,
    RATIOS,
    BinanceFuturesClient,
)
from quantcore.market_data.clock import ClockMonitor, ClockOptions
from quantcore.market_data.futures_recovery import clock_release
from quantcore.market_data.futures_sqlite import SQLiteFuturesStore
from quantcore.market_data.futures_stream import FuturesCollector
from quantcore.market_data.persistence import write_with_retry
from quantcore.market_data.sqlite import CandleStoreError
from quantcore.market_data.streaming import _storage_call
from quantcore.settings import Settings

_HISTORY = {
    "ohlcv": KLINES,
    "funding": FUNDING,
    "open_interest": OPEN_INTEREST_HISTORY,
    **{name: path for path, name in RATIOS.items()},
}
_LOGGER = logging.getLogger("quantcore.market_data.futures")


async def _run(args: argparse.Namespace) -> int:
    if args.command == "read":
        if not args.db.is_file():
            raise ValueError("database file does not exist")
        store = await _storage_call(SQLiteFuturesStore, args.db)
        cutoff = TypeAdapter(UTCTimestamp).validate_python(args.as_of)
        read = store.research_as_of if args.research_only else store.confirmable_as_of
        rows = await _storage_call(read, args.symbol.strip().upper(), cutoff, limit=args.limit)
        for row in rows:
            print(row.model_dump_json())
        return 0
    settings = Settings.from_env()
    clock = ClockMonitor(ClockOptions(), lambda: datetime.now(UTC), monotonic)
    async with BinanceFuturesClient(settings.binance, _LOGGER) as client:
        exchange = await client.probe(clock)
        catalog = await client.catalog(clock)
        if args.command == "catalog":
            print(json.dumps([row.model_dump(mode="json") for row in catalog]))
            return 0

        by_symbol = {row.instrument.symbol: row for row in catalog}
        symbols = tuple(dict.fromkeys(symbol.strip().upper() for symbol in args.symbol))
        if missing := sorted(set(symbols) - by_symbol.keys()):
            raise ValueError(f"symbols absent from Binance USD-M perpetual catalog: {missing}")
        instruments = tuple(by_symbol[symbol].instrument for symbol in symbols)
        interval = INTERVAL.validate_python(args.interval)
        store = await _storage_call(SQLiteFuturesStore, args.db)
        await _storage_call(store.write_futures, (by_symbol[symbol] for symbol in symbols))

        if args.command == "stream":
            stop = asyncio.Event()
            collector = FuturesCollector(
                client,
                store,
                instruments,
                interval,
                _LOGGER,
                statistics_seconds=args.statistics_seconds,
                funding_seconds=args.funding_seconds,
                metrics_seconds=args.metrics_seconds,
            )
            worker = asyncio.create_task(collector.run(stop))
            timer = None
            if args.seconds is not None:
                timer = asyncio.get_running_loop().call_later(args.seconds, stop.set)
            try:
                metrics = await asyncio.shield(worker)
            except asyncio.CancelledError:
                stop.set()
                await worker
                raise
            finally:
                if timer is not None:
                    timer.cancel()
            print(json.dumps(asdict(metrics), sort_keys=True))
            return 0 if metrics.persisted else 1

        timestamp = TypeAdapter(UTCTimestamp)
        start = (
            timestamp.validate_python(args.start)
            if args.start
            else exchange - timedelta(hours=args.hours)
        )
        end = timestamp.validate_python(args.end) if args.end else exchange
        period = PERIOD.validate_python(args.period)
        resources = tuple(dict.fromkeys(args.dataset or _HISTORY))
        counts: dict[str, dict[str, int]] = {}
        for instrument in instruments:
            for name in resources:
                counts[f"{instrument.symbol}:{name}"] = counter = {
                    "received": 0,
                    "inserted": 0,
                    "qualified": 0,
                    "empty_pages": 0,
                }
                async for page in client.history(
                    _HISTORY[name], instrument, start, end, clock, interval=interval, period=period
                ):
                    counter["received"] += len(page)
                    counter["empty_pages"] += int(not page)
                    counter["qualified"] += sum(row.available_at is not None for row in page)
                    generation = clock.qualified_generation()
                    counter["inserted"] += await write_with_retry(
                        store.write_futures, page, release=partial(clock_release, clock, generation)
                    )
            if args.snapshots:
                rows = await client.snapshots(instrument, clock)
                generation = clock.qualified_generation()
                counts[f"{instrument.symbol}:snapshots"] = {
                    "received": len(rows),
                    "inserted": await write_with_retry(
                        store.write_futures, rows, release=partial(clock_release, clock, generation)
                    ),
                    "qualified": sum(row.available_at is not None for row in rows),
                }
        print(json.dumps(counts, sort_keys=True))
        return 0


def _positive_int(value: str) -> int:
    number = int(value)
    if not 0 < number <= 8_760_000:
        raise argparse.ArgumentTypeError("expected a positive value at most 8760000")
    return number


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="command", required=True)
    commands.add_parser("catalog")
    history = commands.add_parser("history")
    stream = commands.add_parser("stream")
    read = commands.add_parser("read")
    read.add_argument("--db", type=Path, required=True)
    read.add_argument("--symbol", required=True)
    read.add_argument("--as-of", required=True, help="ISO 8601 timestamp with timezone")
    read.add_argument("--limit", type=_positive_int, default=1000)
    read.add_argument("--research-only", action="store_true", help="replay stored certificates")
    for command in (history, stream):
        command.add_argument("--symbol", action="append", required=True)
        command.add_argument("--db", type=Path, required=True)
        command.add_argument("--interval", default="1m")
    window = history.add_mutually_exclusive_group(required=True)
    window.add_argument("--start", help="inclusive ISO 8601 timestamp with timezone")
    window.add_argument("--hours", type=_positive_int, help="relative to Binance server time")
    history.add_argument("--end", help="exclusive ISO 8601 timestamp with timezone")
    history.add_argument("--period", default="5m")
    history.add_argument("--dataset", action="append", choices=_HISTORY)
    history.add_argument("--snapshots", action="store_true")
    stream.add_argument("--seconds", type=_positive_int)
    stream.add_argument("--statistics-seconds", type=_positive_int, default=300)
    stream.add_argument("--funding-seconds", type=_positive_int, default=300)
    stream.add_argument("--metrics-seconds", type=_positive_int, default=30)
    args = parser.parse_args()
    logging.basicConfig(level=logging.INFO, format="%(levelname)s %(message)s")
    logging.getLogger("httpx").setLevel(logging.WARNING)
    try:
        return asyncio.run(_run(args))
    except KeyboardInterrupt:
        return 130
    except (BinanceError, CandleStoreError, sqlite3.Error, OSError, ValueError) as exc:
        _LOGGER.error("futures_collection_failed: %s", exc)
        return 1
    except ExceptionGroup as exc:
        _LOGGER.error("futures_stream_failed: %s", exc)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
