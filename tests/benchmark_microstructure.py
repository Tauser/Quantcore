"""Synthetic bounded-queue SQLite throughput benchmark, independent of Binance.

Run with the project Python from the repository root.
"""

import argparse
import asyncio
import json
import os
import platform
import sqlite3
from contextlib import closing
from datetime import UTC, datetime, timedelta
from pathlib import Path
from tempfile import TemporaryDirectory
from time import monotonic, process_time

from quantcore.domain.microstructure import MicroInstrument
from quantcore.market_data.binance_micro import MicroReceipt, stream_observation
from quantcore.market_data.clock import ClockMonitor, ClockOptions
from quantcore.market_data.micro_sqlite import SQLiteMicroStore
from quantcore.market_data.operational import resident_memory_bytes
from quantcore.market_data.persistence import write_with_retry

NOW = datetime(2026, 1, 1, tzinfo=UTC)
MS = int((NOW - timedelta(seconds=1)).timestamp() * 1000)


def percentiles(samples):
    ordered = sorted(samples)
    return {
        f"p{p}": round(ordered[min(len(ordered) - 1, len(ordered) * p // 100)], 3)
        for p in (50, 95, 99)
    }


async def benchmark(path, count, batch_size, queue_size):
    store = SQLiteMicroStore(path)
    store.initialize_micro()
    queue = asyncio.Queue(queue_size)
    instrument = MicroInstrument(
        market="spot", symbol="TESTUSD", base_asset="TEST", quote_asset="USD"
    )
    clock = ClockMonitor(ClockOptions(), lambda: NOW, lambda: 0.0)
    clock.read()
    clock.observe(NOW, NOW, 0, 0)
    receipt = MicroReceipt(NOW, 0)
    queue_peak = 0
    stalled = 0
    peak_rss = resident_memory_bytes() or 0
    writes = []
    queue_delays = []

    async def producer():
        nonlocal queue_peak, stalled
        for trade_id in range(count):
            frame = json.dumps(
                {
                    "e": "trade",
                    "s": instrument.symbol,
                    "E": MS + 1,
                    "T": MS,
                    "t": trade_id,
                    "p": "1.000000000000000000000003",
                    "q": "2",
                    "m": True,
                },
                separators=(",", ":"),
            )
            stalled += queue.full()
            await queue.put((monotonic(), frame))
            queue_peak = max(queue_peak, queue.qsize())

    cpu, started = process_time(), monotonic()
    produced = asyncio.create_task(producer())
    for offset in range(0, count, batch_size):
        batch = [await queue.get() for _ in range(min(batch_size, count - offset))]
        dequeued = monotonic()
        queue_delays.extend((dequeued - stamp) * 1000 for stamp, _ in batch)
        rows = [
            stream_observation(frame, instrument, "trade", "benchmark", receipt, clock)
            for _, frame in batch
        ]
        persist_started = monotonic()
        outcome = await write_with_retry(store.write_micro, rows, release=lambda: NOW)
        assert outcome.inserted == len(batch)
        writes.append((monotonic() - persist_started) * 1000)
        peak_rss = max(peak_rss, resident_memory_bytes() or 0)
    await produced
    elapsed = monotonic() - started
    cpu_percent = 100 * (process_time() - cpu) / elapsed
    with closing(sqlite3.connect(path)) as db:
        assert db.execute("SELECT count(*) FROM micro_events_v1").fetchone() == (count,)
        assert db.execute("PRAGMA integrity_check").fetchone() == ("ok",)
        journal = db.execute("PRAGMA journal_mode").fetchone()[0]
    return {
        "workload": "synthetic Spot trade frames, parsing and SQLite with commit evidence",
        "events": count,
        "batch_size": batch_size,
        "queue_capacity": queue_size,
        "throughput_events_per_second": round(count / elapsed, 2),
        "persistence_ms": percentiles(writes),
        "queue_wait_ms": percentiles(queue_delays),
        "queue_peak": queue_peak,
        "producer_waits": stalled,
        "peak_rss_mib": round(peak_rss / 2**20, 2),
        "cpu_percent_one_core": round(cpu_percent, 2),
        "database_bytes": store.storage_bytes(),
        "sqlite": sqlite3.sqlite_version,
        "journal": journal,
        "python": platform.python_version(),
        "processor": platform.processor(),
        "logical_cpus": os.cpu_count(),
    }


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--events", type=int, default=12000)
    parser.add_argument("--batch", type=int, default=256)
    parser.add_argument("--queue", type=int, default=1024)
    parser.add_argument("--repeats", type=int, default=3)
    parser.add_argument("--directory", type=Path, default=Path(".artifacts"))
    args = parser.parse_args()
    if min(args.events, args.batch, args.queue, args.repeats) < 1:
        parser.error("benchmark counts must be positive")
    args.directory.mkdir(exist_ok=True, parents=True)
    for _ in range(args.repeats):
        with TemporaryDirectory(dir=args.directory) as directory:
            print(
                json.dumps(
                    asyncio.run(
                        benchmark(
                            Path(directory) / "bench.sqlite",
                            args.events,
                            args.batch,
                            args.queue,
                        )
                    ),
                    sort_keys=True,
                )
            )
