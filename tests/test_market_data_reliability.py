"""Offline clock, recovery and crash invariants with synthetic market data."""

import asyncio
import sqlite3
import subprocess
import sys
from contextlib import asynccontextmanager, closing
from datetime import timedelta
from pathlib import Path

import pytest
from test_binance_streaming import (
    LOGGER,
    STREAM,
    ImmediateAttempts,
    SyntheticRest,
    SyntheticSocket,
    at,
    frame,
    observation,
    rest,
    until,
)

from quantcore.market_data.clock import ClockMonitor, ClockOptions
from quantcore.market_data.sqlite import SQLiteCandleStore
from quantcore.market_data.streaming import BinanceKlineCollector, StreamOptions
from quantcore.market_data.websocket import KlineStream

pytestmark = pytest.mark.synthetic


def test_clock_bounds_jumps_stale_samples_and_preserves_source_times() -> None:
    wall = at(100)
    tick = 0.0
    monitor = ClockMonitor(ClockOptions(), lambda: wall, lambda: tick)
    assert monitor.read() == (at(100), 0)
    assert monitor.status(tick).reason == "awaiting_sample"
    assert monitor.status(16).reason == "missing_sample"
    wall += timedelta(milliseconds=200)
    tick = 0.2
    assert monitor.read() == (wall, tick)
    exchange = wall + timedelta(seconds=10.4)
    monitor.observe(exchange, wall, 200, tick)
    status = monitor.status(tick)
    assert status.health == "degraded"
    assert status.sample is not None and status.sample.offset_ms == pytest.approx(10_500)
    assert status.sample.uncertainty_ms == 101
    assert status.sample.exchange_at == exchange and status.sample.received_at == wall
    assert monitor.accepts(exchange, wall, tick)
    assert not monitor.accepts(exchange + timedelta(seconds=3), wall, tick)
    assert monitor.status(16).reason == "stale_sample"

    wall -= timedelta(seconds=20)
    monitor.read()
    assert monitor.status(tick).reason == "local_clock_jump"
    assert not monitor.accepts(wall, wall, tick)
    monitor.observe(wall + timedelta(seconds=31), wall, 0, tick)
    assert monitor.status(tick).reason == "offset_limit"
    monitor.observe(wall, wall, 0, tick)
    assert monitor.status(tick).health == "healthy"
    assert monitor.status(tick).local_jumps == 1


def test_uncertainty_is_exposed_and_not_used_to_accept_future_events() -> None:
    monitor = ClockMonitor(ClockOptions(), lambda: at(20), lambda: 2.2)
    monitor.observe(at(25), at(20), 2_200, 2.2)
    assert monitor.status(2.2).reason == "uncertain_sample"
    assert not monitor.accepts(at(25), at(20), 2.2)


def test_sqlite_crash_keeps_commits_discards_uncommitted_and_reopens_gap(tmp_path: Path) -> None:
    path = tmp_path / "synthetic-crash.sqlite3"
    store = SQLiteCandleStore(path)
    store.initialize_checkpoint(STREAM.series, at(0))
    assert store.record_coverage(STREAM.series, at(0), at(60), [(at(0), at(60))], at(120))
    store.write_observations([observation(opening=60, event=120, final=True)])
    code = """
import os, sqlite3, sys
db = sqlite3.connect(sys.argv[1])
db.execute("PRAGMA cache_size=4")
db.execute("BEGIN IMMEDIATE")
db.execute("DELETE FROM candles")
db.execute("DELETE FROM stream_gaps")
db.execute("UPDATE stream_checkpoints SET next_open='never committed'")
db.execute("CREATE TABLE uncommitted (payload BLOB)")
db.execute("INSERT INTO uncommitted VALUES (zeroblob(200000))")
os._exit(73)
"""
    child = subprocess.run([sys.executable, "-c", code, str(path)], timeout=10, check=False)
    assert child.returncode == 73
    reopened = SQLiteCandleStore(path)
    state = reopened.series_storage([STREAM.series])[STREAM.series]
    assert state.pending_gap_ranges == 1 and state.checkpoint == at(60)
    assert state.latest_final_open == at(60)
    with closing(sqlite3.connect(path)) as db:
        assert db.execute("PRAGMA integrity_check").fetchall() == [("ok",)]
        assert not db.execute("SELECT 1 FROM sqlite_schema WHERE name='uncommitted'").fetchall()


def test_reader_snapshot_and_writer_retry_in_runtime_journal_mode(tmp_path: Path) -> None:
    path = tmp_path / "synthetic-lock.sqlite3"
    store = SQLiteCandleStore(path)
    with (
        closing(sqlite3.connect(path, timeout=0.05)) as reader,
        closing(sqlite3.connect(path, timeout=0.05)) as writer,
    ):
        mode = reader.execute("PRAGMA journal_mode").fetchone()[0]
        reader.execute("BEGIN")
        assert reader.execute("SELECT count(*) FROM stream_checkpoints").fetchone() == (0,)
        writer.execute(
            "INSERT INTO stream_checkpoints VALUES (?, ?, ?, ?, ?)",
            (*STREAM.series, at(0).isoformat()),
        )
        if mode == "wal":
            writer.commit()
        else:
            with pytest.raises(sqlite3.OperationalError, match="locked"):
                writer.commit()
        assert reader.execute("SELECT count(*) FROM stream_checkpoints").fetchone() == (0,)
        reader.commit()
        writer.commit()
        assert reader.execute("SELECT count(*) FROM stream_checkpoints").fetchone() == (1,)
    with closing(store._connect()) as db:
        assert db.execute("PRAGMA synchronous").fetchone() == (2 if mode == "wal" else 3,)


def test_indexed_series_status_uses_durable_conflicts_and_ranges(tmp_path: Path) -> None:
    path = tmp_path / "synthetic-status.sqlite3"
    store = SQLiteCandleStore(path)
    store.write_observations(
        [
            observation(event=60, final=True),
            observation(event=61, final=True, close="1.1"),
            observation(opening=60, event=70),
        ]
    )
    store.initialize_checkpoint(STREAM.series, at(60))
    assert store.record_coverage(STREAM.series, at(60), at(120), [(at(60), at(120))], at(120))
    # Remove the v3-only indexes to exercise migration of a populated v2 database.
    with closing(sqlite3.connect(path)) as db, db:
        db.execute("DROP INDEX candles_latest_final")
        db.execute("DROP INDEX candle_conflicts_series")
        db.execute("PRAGMA user_version = 2")
    other = ("binance", "spot", "OTHER/USD", "1m")
    states = SQLiteCandleStore(path).series_storage([STREAM.series, other])
    state = states[STREAM.series]
    assert state.latest_final_open == at(0) and state.checkpoint == at(120)
    assert state.pending_gap_ranges == state.conflict_records == 1
    assert states[other].latest_final_open is None
    assert states[other].pending_gap_ranges == states[other].conflict_records == 0


def test_series_silence_is_independent_of_connection_and_other_symbols(tmp_path: Path) -> None:
    async def scenario() -> None:
        other = KlineStream(STREAM.symbol, type(STREAM.interval).parse("1s"))
        tick = 0.0
        store = SQLiteCandleStore(tmp_path / "synthetic-silence.sqlite3")
        store.write_observations([observation(event=60, final=True)])
        store.initialize_checkpoint(STREAM.series, at(60))
        collector = BinanceKlineCollector(
            SyntheticRest(),
            store,
            [STREAM, other],
            LOGGER,
            StreamOptions(series_silence=4, clock=ClockOptions(jump_ms=10_000)),
            now=lambda: at(60) + timedelta(seconds=tick),
            tick=lambda: tick,
        )
        collector.metrics.connection_state = "connected"
        collector._connected_tick = 0
        collector._clock.observe(at(60), at(60), 0, 0)
        tick = 6
        await collector._enqueue(frame(opening=60, event=66), at(66))
        await collector._report()
        status = collector.last_status
        assert status is not None and status.connection_state == "connected"
        active, silent = status.series
        assert active.health == "healthy" and active.raw_receive_delay_ms == 0
        assert silent.health == "unavailable" and silent.last_received_at is None
        assert store.record_coverage(STREAM.series, at(60), at(120), [(at(60), at(120))], at(66))
        await collector._report()
        assert collector.last_status.series[0].health == "recovering"

    asyncio.run(scenario())


def test_retry_after_temporary_storage_failure_and_restart_with_gap(tmp_path: Path) -> None:
    class FailOnce(SQLiteCandleStore):
        failed = False

        def write_observations(self, candles):
            if not self.failed:
                self.failed = True
                raise sqlite3.OperationalError("synthetic busy")
            return super().write_observations(candles)

    async def scenario() -> None:
        path = tmp_path / "synthetic-retry.sqlite3"
        first = SQLiteCandleStore(path)
        first.initialize_checkpoint(STREAM.series, at(0))
        assert first.record_coverage(STREAM.series, at(0), at(60), [(at(0), at(60))], at(70))
        store = FailOnce(path)
        client = SyntheticRest()
        client.candles = {0: rest(0), 60: rest(60)}
        client.resume.set()
        socket = SyntheticSocket({"id": 1, "result": None})

        @asynccontextmanager
        async def connect():
            yield socket

        collector = BinanceKlineCollector(
            client,
            store,
            [STREAM],
            LOGGER,
            StreamOptions(supervision_interval=0.02),
            connector=connect,
            connection_limiter=ImmediateAttempts(),
            now=lambda: client.time,
        )
        stop = asyncio.Event()
        async with asyncio.TaskGroup() as group:
            group.create_task(collector.run(stop))
            try:
                await until(
                    lambda: (
                        store.checkpoint(STREAM.series) == at(120)
                        and store.due_gap(STREAM.series, at(151)) is None
                        and collector.metrics.recovered_gap_ranges == 1
                    )
                )
            finally:
                stop.set()
        assert collector.metrics.persistence_failures == 1
        assert collector.metrics.recovered_gap_ranges == 1
        assert len(store.read_series(*STREAM.series)) == 2

    asyncio.run(scenario())


def test_clock_jump_discards_queued_observation_and_recovers_from_fresh_sample(
    tmp_path: Path,
) -> None:
    async def scenario() -> None:
        wall = at(65)
        tick = 0.0
        store = SQLiteCandleStore(tmp_path / "synthetic-jump.sqlite3")
        collector = BinanceKlineCollector(
            SyntheticRest(),
            store,
            [STREAM],
            LOGGER,
            now=lambda: wall,
            tick=lambda: tick,
        )
        collector._clock.observe(wall, wall, 0, tick)
        await collector._enqueue(frame(event=60, final=True), wall)
        assert collector._queue.qsize() == 1
        wall -= timedelta(seconds=2)
        reader = asyncio.create_task(collector._consume())
        try:
            await collector._queue.join()
            assert collector.metrics.clock_rejections == 1
            assert store.read_series(*STREAM.series) == ()
            assert collector._clock.status(tick).health == "inconsistent"

            collector._clock.observe(wall, wall, 0, tick)
            await collector._enqueue(frame(event=60, final=True), wall)
            await collector._queue.join()
            (stored,) = store.read_series(*STREAM.series)
            assert stored.event_at == at(60)
            assert stored.provenance.collected_at == at(63)
            await collector._report()
            status = collector.last_status
            assert status is not None
            assert status.series[0].last_processed_at == at(63)
            assert status.series[0].last_persisted_at == at(63)
        finally:
            reader.cancel()
            await asyncio.gather(reader, return_exceptions=True)

    asyncio.run(scenario())


def test_consecutive_disconnects_preserve_recovery_and_final(tmp_path: Path) -> None:
    async def scenario() -> None:
        store = SQLiteCandleStore(tmp_path / "synthetic-disconnects.sqlite3")
        client = SyntheticRest()
        client.candles = {0: rest(0), 60: rest(60)}
        client.resume.set()
        ack = {"id": 1, "result": None}
        sockets = iter(
            (
                SyntheticSocket(ack, OSError("synthetic disconnect one")),
                SyntheticSocket(ack, OSError("synthetic disconnect two")),
                SyntheticSocket(ack, frame(opening=120, event=180, final=True)),
            )
        )

        @asynccontextmanager
        async def connect():
            yield next(sockets)

        client.time = at(181)
        collector = BinanceKlineCollector(
            client,
            store,
            [STREAM],
            LOGGER,
            StreamOptions(reconnect_initial=0.001, reconnect_max=0.001),
            connector=connect,
            connection_limiter=ImmediateAttempts(),
            now=lambda: client.time,
        )
        stop = asyncio.Event()
        async with asyncio.TaskGroup() as group:
            group.create_task(collector.run(stop))
            try:
                await until(lambda: collector.metrics.candles_finalized == 3)
            finally:
                stop.set()
        assert collector.metrics.reconnects == 2
        assert store.latest_final_open(STREAM.series) == at(120)
        assert len(store.read_series(*STREAM.series)) == 3

    asyncio.run(scenario())
