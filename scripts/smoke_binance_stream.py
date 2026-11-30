"""Explicit online smoke of REST and WebSocket finals across four Binance Spot series."""

import argparse
import asyncio
import json
import sqlite3
from contextlib import closing
from dataclasses import asdict
from datetime import datetime
from pathlib import Path
from tempfile import TemporaryDirectory

from quantcore.logging import create_logger
from quantcore.market_data.binance import BinanceError, BinanceSpotClient, SpotInterval
from quantcore.market_data.sqlite import SQLiteCandleStore
from quantcore.market_data.streaming import BinanceKlineCollector
from quantcore.market_data.websocket import KlineStream
from quantcore.settings import Settings


def finals(store: SQLiteCandleStore, streams: list[KlineStream]) -> dict[str, dict[str, int]]:
    result = {}
    for stream in streams:
        rows = store.read_series(*stream.series)
        assert len({row.key for row in rows}) == len(rows)
        result[stream.name] = {
            transport: sum(row.is_final and row.provenance.transport == transport for row in rows)
            for transport in ("rest", "websocket")
        }
    return result


async def smoke(symbols: list[str], intervals: list[str], timeout: int) -> None:
    settings = Settings.from_env()
    logger = create_logger(settings.log_level)
    with TemporaryDirectory() as directory:
        path = Path(directory) / "stream.sqlite3"
        store = SQLiteCandleStore(path)
        async with BinanceSpotClient(settings.binance, logger) as client:
            async with asyncio.timeout(30):
                instruments = [await client.resolve_symbol(symbol) for symbol in symbols]
            streams = [
                KlineStream(symbol, SpotInterval.parse(interval))
                for symbol in instruments
                for interval in intervals
            ]
            collector = BinanceKlineCollector(client, store, streams, logger)
            stop = asyncio.Event()
            async with asyncio.TaskGroup() as group:
                group.create_task(collector.run(stop))
                try:
                    async with asyncio.timeout(timeout):
                        while True:
                            counts = await asyncio.to_thread(finals, store, streams)
                            if all(all(series.values()) for series in counts.values()):
                                break
                            await asyncio.sleep(0.5)
                except TimeoutError:
                    pass
                finally:
                    stop.set()
        counts = finals(SQLiteCandleStore(path), streams)
        with closing(sqlite3.connect(path)) as db:
            assert db.execute("PRAGMA integrity_check").fetchall() == [("ok",)]
        assert collector.last_status is not None
        print(
            json.dumps(
                {
                    "source": "binance_spot_public",
                    "finals": counts,
                    "status": asdict(collector.last_status),
                },
                default=datetime.isoformat,
            )
        )
        assert all(all(series.values()) for series in counts.values()), (
            "every series must persist both a REST final and an explicit WebSocket final"
        )
        assert collector.metrics.persistence_failures == 0
        assert collector.last_status.storage_status_available


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--symbol", action="append")
    parser.add_argument("--interval", action="append")
    parser.add_argument("--timeout", type=int, default=95)
    args = parser.parse_args()
    if args.timeout < 1:
        parser.error("--timeout must be positive")
    try:
        asyncio.run(
            smoke(
                args.symbol or ["BTC/USDT", "ETH/USDT"], args.interval or ["1s", "1m"], args.timeout
            )
        )
    except (BinanceError, TimeoutError, AssertionError) as exc:
        raise SystemExit(str(exc) or type(exc).__name__) from None
