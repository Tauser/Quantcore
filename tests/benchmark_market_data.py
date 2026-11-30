"""Deterministic load test with synthetic Binance WebSocket frames and temporary SQLite."""

import argparse
import asyncio
import json
import logging
import os
import platform
import sqlite3
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager, closing
from datetime import timedelta
from pathlib import Path
from tempfile import TemporaryDirectory
from time import monotonic, perf_counter, process_time

from test_binance_streaming import ImmediateAttempts, SyntheticRest, at, frame, ms

from quantcore.domain.ohlcv import OHLCVCandleV2
from quantcore.market_data.binance import KlinePage, ServerClockReading, SpotInterval, SpotSymbol
from quantcore.market_data.operational import resident_memory_bytes
from quantcore.market_data.sqlite import LATEST_FINAL_SQL, SQLiteCandleStore
from quantcore.market_data.streaming import BinanceKlineCollector, StreamOptions
from quantcore.market_data.websocket import KlineStream


class SyntheticLoadSocket:
    def __init__(self, streams: list[KlineStream], rounds: int) -> None:
        self.streams = streams
        self.rounds = rounds
        self.delivered = 0
        self.sent_at: dict[tuple[str, int], float] = {}
        self.acknowledged = False

    async def send(self, message: str) -> None:
        assert json.loads(message)["params"] == [stream.name for stream in self.streams]

    async def recv(self) -> str:
        if not self.acknowledged:
            self.acknowledged = True
            return '{"id":1,"result":null}'
        offset, index = divmod(self.delivered, len(self.streams))
        if offset >= self.rounds:
            await asyncio.Future()
        stream = self.streams[index]
        symbol = stream.symbol.source_symbol
        payload = frame(t=ms(at(offset)), T=ms(at(offset + 1)) - 1, s=symbol, i="1s", x=True)
        payload["stream"] = stream.name
        payload["data"]["E"] = ms(at(offset + 1))
        payload["data"]["s"] = symbol
        self.sent_at[stream.series[2], offset] = perf_counter()
        self.delivered += 1
        return json.dumps(payload)


class SyntheticLoadRest(SyntheticRest):
    def __init__(self, now) -> None:
        self.now = now

    async def server_clock_reading(self) -> ServerClockReading:
        wall = self.now()
        return ServerClockReading(wall, wall, 0)

    async def kline_page(self, *args, **kwargs):
        return KlinePage((), 0)


class TimedStore(SQLiteCandleStore):
    def __init__(self, path: Path, source: SyntheticLoadSocket) -> None:
        super().__init__(path)
        self.source = source
        self.latencies_ms: list[float] = []

    def write_observations(self, candles):
        batch: list[OHLCVCandleV2] = list(candles)
        result = super().write_observations(batch)
        finished = perf_counter()
        self.latencies_ms.extend(
            (
                finished
                - self.source.sent_at.pop(
                    (candle.key.symbol, int((candle.key.open_time - at(0)).total_seconds()))
                )
            )
            * 1_000
            for candle in batch
        )
        return result


async def load(count: int, rounds: int, queue: int) -> dict[str, object]:
    logger = logging.Logger("synthetic-load")
    logger.addHandler(logging.NullHandler())
    streams = [
        KlineStream(
            SpotSymbol.model_validate(
                {
                    "symbol": f"TEST{index}USD",
                    "baseAsset": f"TEST{index}",
                    "quoteAsset": "USD",
                    "status": "TRADING",
                    "isSpotTradingAllowed": True,
                }
            ),
            SpotInterval.parse("1s"),
        )
        for index in range(count)
    ]
    socket = SyntheticLoadSocket(streams, rounds)

    @asynccontextmanager
    async def connect() -> AsyncIterator[SyntheticLoadSocket]:
        yield socket

    with TemporaryDirectory(prefix="quantcore-synthetic-") as directory:
        path = Path(directory) / "benchmark.sqlite3"
        store = TimedStore(path, socket)
        started = monotonic()
        cpu_start = process_time()
        memory_start = resident_memory_bytes()
        rss_samples = [] if memory_start is None else [memory_start]

        def wall():
            return at(rounds + 1) + timedelta(seconds=monotonic() - started)

        collector = BinanceKlineCollector(
            SyntheticLoadRest(wall),
            store,
            streams,
            logger,
            StreamOptions(queue_size=queue, receive_timeout=120, supervision_interval=0.25),
            connector=connect,
            connection_limiter=ImmediateAttempts(),
            now=wall,
        )
        stop = asyncio.Event()
        expected = count * rounds
        async with asyncio.TaskGroup() as group:
            group.create_task(collector.run(stop))
            try:
                async with asyncio.timeout(120):
                    while collector.metrics.persisted < expected:
                        rss = resident_memory_bytes()
                        if rss is not None:
                            rss_samples.append(rss)
                        await asyncio.sleep(0.01)
            finally:
                stop.set()
        elapsed = monotonic() - started
        cpu = process_time() - cpu_start
        assert collector.last_status is not None
        status = collector.last_status
        with closing(sqlite3.connect(path)) as db:
            assert db.execute("PRAGMA integrity_check").fetchall() == [("ok",)]
            assert db.execute("SELECT count(*) FROM candles").fetchone() == (expected,)
            plan = db.execute(
                "EXPLAIN QUERY PLAN " + LATEST_FINAL_SQL,
                streams[0].series,
            ).fetchall()
            mode = db.execute("PRAGMA journal_mode").fetchone()[0]
        assert status.storage_status_available and status.queue_depth == 0
        assert 0 < status.queue_high_water <= queue
        assert len(store.latencies_ms) == expected and not socket.sent_at
        assert collector.metrics.events_received == collector.metrics.persisted == expected
        assert collector.metrics.persistence_failures == collector.metrics.reconnects == 0
        latencies = sorted(store.latencies_ms)
        return {
            "source": "synthetic",
            "streams": count,
            "rounds": rounds,
            "events": expected,
            "elapsed_s": round(elapsed, 3),
            "events_s": round(expected / elapsed, 1),
            "cpu_percent_one_core": round(cpu / elapsed * 100, 1),
            "rss_start_bytes": memory_start,
            "rss_max_sample_bytes": max(rss_samples, default=None),
            "queue_limit": queue,
            "queue_high_water": status.queue_high_water,
            "database_bytes": status.sqlite_bytes,
            "journal_mode": mode,
            "latency_ms": {
                f"p{p}": round(latencies[(p * expected + 99) // 100 - 1], 3)
                for p in (50, 95, 99, 100)
            },
            "latest_final_plan": [row[3] for row in plan],
        }


async def main(counts: list[int], rounds: int, queue: int) -> None:
    print(
        json.dumps(
            {
                "python": platform.python_version(),
                "sqlite": sqlite3.sqlite_version,
                "platform": platform.platform(),
                "processor": os.environ.get("PROCESSOR_IDENTIFIER") or platform.processor(),
                "logical_cpus": os.cpu_count(),
            }
        ),
        flush=True,
    )
    for count in counts:
        print(json.dumps(await load(count, rounds, queue)), flush=True)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--streams", type=int, choices=(10, 25, 50, 100), action="append")
    parser.add_argument("--rounds", type=int, default=40)
    parser.add_argument("--queue", type=int, default=64)
    args = parser.parse_args()
    if not 1 <= args.rounds <= 10_000 or not 1 <= args.queue <= 100_000:
        parser.error("expected 1..10000 rounds and 1..100000 queue slots")
    asyncio.run(main(args.streams or [10, 25, 50, 100], args.rounds, args.queue))
