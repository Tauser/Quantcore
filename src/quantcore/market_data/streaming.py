"""Continuous Binance Spot collection with SQLite-backed REST recovery."""

import asyncio
import json
import sqlite3
from collections.abc import Callable, Sequence
from contextlib import AbstractAsyncContextManager
from dataclasses import asdict, dataclass, field, replace
from datetime import UTC, datetime, timedelta
from logging import Logger
from math import isfinite
from random import uniform
from time import monotonic, process_time
from typing import Literal, Protocol

from pydantic import ValidationError
from websockets.asyncio.client import connect
from websockets.exceptions import InvalidStatus, WebSocketException

from quantcore.domain.ohlcv import OHLCVCandleV3, TimedCandle
from quantcore.market_data.binance import (
    EPOCH,
    MILLISECOND,
    BinanceDataError,
    BinanceError,
    BinanceSpotClient,
    RestRateLimiter,
)
from quantcore.market_data.clock import ClockMonitor, ClockOptions, ClockStatus
from quantcore.market_data.operational import (
    OperationalStatus,
    SeriesHealth,
    SeriesStatus,
    resident_memory_bytes,
)
from quantcore.market_data.sqlite import (
    CandleStoreError,
    ObservationWrite,
    SeriesStorage,
    SQLiteCandleStore,
)
from quantcore.market_data.websocket import (
    MAX_STREAMS,
    STREAM_URL,
    KlineStream,
    ReceivedKline,
    decode_frame,
    normalize_message,
)

_CONNECTION_LIMITER = RestRateLimiter()
_PAGE_SIZE = 1000


async def _storage_call[Result, **Params](
    operation: Callable[Params, Result], /, *args: Params.args, **kwargs: Params.kwargs
) -> Result:
    worker = asyncio.create_task(asyncio.to_thread(operation, *args, **kwargs))
    try:
        return await asyncio.shield(worker)
    except asyncio.CancelledError:
        await worker
        raise


class FrameSocket(Protocol):
    async def send(self, message: str) -> None: ...

    async def recv(self) -> str | bytes: ...


type Connector = Callable[[], AbstractAsyncContextManager[FrameSocket]]


class _RestartConnection(Exception):
    pass


@dataclass(frozen=True)
class StreamOptions:
    reconnect_initial: float = 1.0
    reconnect_max: float = 60.0
    queue_size: int = 256
    frame_queue: int = 16
    queue_timeout: float = 5.0
    receive_timeout: float = 15.0
    supervision_interval: float = 5.0
    rest_settle_seconds: float = 30.0
    initial_candles: int = 2
    series_silence: float = 10.0
    clock: ClockOptions = field(default_factory=ClockOptions)

    def __post_init__(self) -> None:
        if not all(
            isfinite(value) and value > 0
            for value in (
                self.reconnect_initial,
                self.reconnect_max,
                self.queue_timeout,
                self.receive_timeout,
                self.supervision_interval,
                self.rest_settle_seconds,
                self.series_silence,
            )
        ):
            raise ValueError("stream timeouts and intervals must be finite and positive")
        if self.reconnect_initial > self.reconnect_max or self.queue_timeout > 15:
            raise ValueError("invalid reconnect bounds or queue timeout above 15 seconds")
        if not all(
            type(value) is int and 1 <= value <= 100_000
            for value in (self.queue_size, self.frame_queue, self.initial_candles)
        ):
            raise ValueError("stream queue sizes and initial candle count must be in 1..100000")


@dataclass
class StreamMetrics:
    connection_state: str = "starting"
    last_event_received: str | None = None
    candles_processed: int = 0
    candles_finalized: int = 0
    duplicates: int = 0
    gaps: int = 0
    reconnects: int = 0
    persistence_failures: int = 0
    latency_ms: float | None = None
    exchange_minus_local_ms: float | None = None
    out_of_order: int = 0
    late: int = 0
    final_regressions: int = 0
    conflicts: int = 0
    invalid_events: int = 0
    backpressure: int = 0
    recovery_failures: int = 0
    events_received: int = 0
    persisted: int = 0
    clock_rejections: int = 0
    clock_probe_failures: int = 0
    recovered_gap_ranges: int = 0
    websocket_errors: int = 0
    rest_errors: int = 0


@dataclass
class _SeriesRuntime:
    last_event: datetime | None = None
    received: datetime | None = None
    received_tick: float | None = None
    raw_delay_ms: float | None = None
    processed: datetime | None = None
    persisted: datetime | None = None
    recovery: Literal["idle", "running", "pending", "failed", "blocked"] = "idle"
    write_failed: bool = False
    temporal_rejection: bool = False


class BinanceKlineCollector:
    def __init__(
        self,
        client: BinanceSpotClient,
        store: SQLiteCandleStore,
        streams: Sequence[KlineStream],
        logger: Logger,
        options: StreamOptions = StreamOptions(),
        *,
        connector: Connector | None = None,
        connection_limiter: RestRateLimiter = _CONNECTION_LIMITER,
        now: Callable[[], datetime] = lambda: datetime.now(UTC),
        tick: Callable[[], float] = monotonic,
    ) -> None:
        self._streams = {stream.name: stream for stream in streams}
        self._runtime = {stream.series: _SeriesRuntime() for stream in streams}
        if not (
            1 <= len(streams) <= MAX_STREAMS
            and len(streams) == len(self._streams) == len(self._runtime)
        ):
            raise ValueError("configure 1 to 1024 distinct Binance kline streams")
        self._client = client
        self._store = store
        self._logger = logger
        self._options = options
        self._connect = connector or self._open
        self._limiter = connection_limiter
        self._clock = ClockMonitor(options.clock, now, tick)
        self._queue_peak = 0
        self._last_processing_ms: float | None = None
        self._last_persistence_ms: float | None = None
        self._reports_since: tuple[float, float, int, int] | None = None
        self._connected_tick: float | None = None
        self.last_status: OperationalStatus | None = None
        self._queue: asyncio.Queue[ReceivedKline] = asyncio.Queue(options.queue_size)
        self._repair_requested = asyncio.Event()
        self._first_connection_at: datetime | None = None
        self._earliest_open: dict[str, datetime] = {}
        self._latest: dict[str, tuple[datetime, datetime]] = {}
        self._existing: dict[str, datetime | None] = {}
        self.metrics = StreamMetrics()

    def _open(self) -> AbstractAsyncContextManager[FrameSocket]:
        # websockets echoes the peer's ping payload automatically.
        return connect(
            STREAM_URL,
            ping_interval=None,
            open_timeout=self._options.receive_timeout,
            close_timeout=5,
            max_size=16_384,
            max_queue=self._options.frame_queue,
        )

    async def run(self, stop: asyncio.Event) -> None:
        try:
            while not stop.is_set():
                try:
                    existing = await _storage_call(self._store.series_storage, tuple(self._runtime))
                except (sqlite3.Error, OSError) as exc:
                    self.metrics.persistence_failures += 1
                    self._logger.warning(
                        "binance_stream_startup_storage_failed",
                        extra={"fields": {"kind": type(exc).__name__}},
                    )
                    try:
                        async with asyncio.timeout(self._options.supervision_interval):
                            await stop.wait()
                    except TimeoutError:
                        continue
                else:
                    self._existing = {
                        name: existing[stream.series].latest_final_open
                        for name, stream in self._streams.items()
                    }
                    break
            if stop.is_set():
                return
            async with asyncio.TaskGroup() as group:
                consumer = group.create_task(self._consume())
                receiver = group.create_task(self._connections())
                repair = group.create_task(self._supervise())
                clock = group.create_task(self._probe_clock())
                reporting = group.create_task(self._status_loop())
                try:
                    await stop.wait()
                finally:
                    receiver.cancel()
                    repair.cancel()
                    clock.cancel()
                    reporting.cancel()
                    await asyncio.gather(receiver, repair, clock, reporting, return_exceptions=True)
                    if not consumer.done() and not consumer.cancelling():
                        await self._queue.join()
                    consumer.cancel()
        finally:
            self.metrics.connection_state = "stopped"
            await self._report()

    async def _connections(self) -> None:
        delay = self._options.reconnect_initial
        loop = asyncio.get_running_loop()
        while True:
            self.metrics.connection_state = "connecting"
            started = loop.time()
            # One attempt per 1.01 seconds across collectors, under 300 per five minutes.
            try:
                await self._limiter.acquire("websocket", 1.01, self._options.reconnect_max)
                async with self._connect() as socket:
                    await self._receive(socket)
            except BinanceError as exc:
                self._disconnected(exc)
            except InvalidStatus as exc:
                raw = exc.response.headers.get("Retry-After", "")
                if raw.isascii() and raw.isdecimal() and len(raw) <= 12:
                    self._limiter.defer(int(raw), status=exc.response.status_code)
                elif exc.response.status_code in (418, 429):
                    self._limiter.defer(120, status=exc.response.status_code)
                self._disconnected(exc)
            except (WebSocketException, _RestartConnection, OSError) as exc:
                if loop.time() - started >= 30:
                    delay = self._options.reconnect_initial
                self._disconnected(exc)
            await asyncio.sleep(uniform(delay / 2, delay))
            delay = min(self._options.reconnect_max, delay * 2)

    def _disconnected(self, exc: Exception) -> None:
        self.metrics.connection_state = "disconnected"
        self.metrics.reconnects += 1
        self.metrics.websocket_errors += 1
        self._logger.warning(
            "binance_stream_disconnected", extra={"fields": {"kind": type(exc).__name__}}
        )

    async def _receive(self, socket: FrameSocket) -> None:
        async with asyncio.timeout(self._options.receive_timeout):
            await socket.send(
                json.dumps({"method": "SUBSCRIBE", "params": list(self._streams), "id": 1})
            )
            while True:
                message = await socket.recv()
                received_at, _ = self._clock.read()
                try:
                    payload = decode_frame(message)
                except BinanceDataError:
                    self.metrics.invalid_events += 1
                    continue
                if isinstance(payload, dict) and ("id" in payload or "code" in payload):
                    if payload == {"result": None, "id": 1} and type(payload["id"]) is int:
                        break
                    raise _RestartConnection("Binance rejected subscription")
                await self._enqueue(payload, received_at)
        self.metrics.connection_state = "connected"
        _, self._connected_tick = self._clock.read()
        if self._first_connection_at is None:
            self._first_connection_at = received_at
        self._repair_requested.set()
        while True:
            async with asyncio.timeout(self._options.receive_timeout):
                message = await socket.recv()
            received_at, _ = self._clock.read()
            try:
                payload = decode_frame(message)
            except BinanceDataError:
                self.metrics.invalid_events += 1
                continue
            await self._enqueue(payload, received_at)

    async def _enqueue(self, payload: object, received_at: datetime) -> None:
        try:
            receipt = normalize_message(payload, self._streams, received_at)
        except BinanceDataError:
            self.metrics.invalid_events += 1
            return
        if receipt is None:
            raise _RestartConnection("Binance announced server shutdown")
        self.metrics.last_event_received = received_at.isoformat()
        self.metrics.latency_ms = (received_at - receipt.event_at) / MILLISECOND
        self.metrics.events_received += 1
        runtime = self._runtime[receipt.stream.series]
        _, tick = self._clock.read()
        runtime.last_event = receipt.event_at
        runtime.received = received_at
        runtime.received_tick = tick
        runtime.raw_delay_ms = self.metrics.latency_ms
        if not self._clock.accepts(receipt.event_at, received_at, tick):
            runtime.temporal_rejection = True
            self.metrics.clock_rejections += 1
            return
        runtime.temporal_rejection = False
        receipt = replace(
            receipt,
            clock_generation=self._clock.generation,
            received_tick=tick,
            clock_qualified=self._clock.status(tick).health == "healthy",
        )
        name = receipt.stream.name
        self._earliest_open.setdefault(name, receipt.opening)
        self._earliest_open[name] = min(self._earliest_open[name], receipt.opening)
        latest_open, latest_event = self._latest.get(name, (receipt.opening, receipt.event_at))
        if receipt.opening < latest_open or receipt.event_at < latest_event:
            self.metrics.out_of_order += 1
        self._latest[name] = max(latest_open, receipt.opening), max(latest_event, receipt.event_at)
        if self._queue.full():
            self.metrics.backpressure += 1
        try:
            async with asyncio.timeout(self._options.queue_timeout):
                await self._queue.put(receipt)
                self._queue_peak = max(self._queue_peak, self._queue.qsize())
        except TimeoutError:
            raise _RestartConnection("Binance event queue is saturated") from None

    async def _consume(self) -> None:
        while True:
            receipt = await self._queue.get()
            batch = [receipt]
            while len(batch) < 64 and not self._queue.empty():
                batch.append(self._queue.get_nowait())
            try:
                observations: list[TimedCandle] = []
                for receipt in batch:
                    wall, tick = self._clock.read()
                    runtime = self._runtime[receipt.stream.series]
                    if receipt.clock_generation != self._clock.generation or (
                        self._clock.status(tick).health == "inconsistent"
                        or wall < receipt.received_at
                    ):
                        runtime.temporal_rejection = True
                        self.metrics.clock_rejections += 1
                        continue
                    try:
                        observations.append(
                            replace(
                                receipt,
                                clock_qualified=receipt.clock_qualified
                                and self._clock.status(tick).health == "healthy",
                            ).observation(wall)
                        )
                        runtime.processed = wall
                        self._last_processing_ms = (tick - receipt.received_tick) * 1_000
                    except ValidationError:
                        self.metrics.invalid_events += 1
                if observations and not await self._persist(observations):
                    self._repair_requested.set()
            finally:
                for _ in batch:
                    self._queue.task_done()

    async def _persist(self, observations: Sequence[TimedCandle]) -> bool:
        _, started = self._clock.read()
        generation = self._clock.generation
        if self._clock.status(started).health == "inconsistent":
            self.metrics.clock_rejections += len(observations)
            return False
        try:
            results = await _storage_call(self._store.write_observations, observations)
            committed, finished = self._clock.read()
            if (
                generation == self._clock.generation
                and self._clock.status(finished).health == "healthy"
            ):
                candidates = [
                    row
                    for row in observations
                    if isinstance(row, OHLCVCandleV3) and row.clock_qualified and row.is_final
                ]
                if candidates:
                    await _storage_call(self._store.certify_candles, candidates, committed)
        except (OSError, sqlite3.Error, CandleStoreError, ValidationError) as exc:
            self.metrics.persistence_failures += 1
            for candle in observations:
                key = candle.key
                self._runtime[key.venue, key.market, key.symbol, key.timeframe].write_failed = True
            self._logger.error(
                "binance_stream_persistence_failed",
                extra={"fields": {"kind": type(exc).__name__}},
            )
            return False
        trustworthy = generation == self._clock.generation
        self._last_persistence_ms = (finished - started) * 1_000
        for candle, result in zip(observations, results, strict=True):
            self._record(candle, result)
            key = candle.key
            runtime = self._runtime[key.venue, key.market, key.symbol, key.timeframe]
            runtime.write_failed = False
            if result.disposition in ("inserted", "updated"):
                runtime.persisted = (
                    committed if trustworthy and committed >= candle.available_at else None
                )
                self.metrics.persisted += 1
        return True

    def _record(self, candle: TimedCandle, result: ObservationWrite) -> None:
        self.metrics.candles_processed += 1
        self.metrics.candles_finalized += result.became_final
        self.metrics.duplicates += result.disposition == "duplicate"
        self.metrics.late += result.disposition == "late"
        self.metrics.final_regressions += result.disposition == "regression"
        if result.conflict:
            self.metrics.conflicts += 1
            self._logger.warning(
                "binance_candle_conflict",
                extra={
                    "fields": {
                        "symbol": candle.key.symbol,
                        "timeframe": candle.key.timeframe,
                        "open_time": candle.key.open_time.isoformat(),
                        "transport": candle.provenance.transport,
                        "outcome": result.disposition,
                    }
                },
            )

    async def _supervise(self) -> None:
        while True:
            self._repair_requested.clear()
            if self._first_connection_at is not None:
                await self._repair()
            try:
                async with asyncio.timeout(self._options.supervision_interval):
                    await self._repair_requested.wait()
            except TimeoutError:
                pass

    async def _probe_clock(self) -> None:
        while True:
            self._clock.read()
            generation = self._clock.generation
            try:
                async with asyncio.timeout(self._options.clock.interval):
                    reading = await self._client.server_clock_reading()
            except BinanceError, TimeoutError:
                self._clock.failed = True
                self.metrics.clock_probe_failures += 1
                self.metrics.rest_errors += 1
            else:
                _, finished = self._clock.read()
                if generation == self._clock.generation:
                    first_or_restored = self._clock.sample_tick is None
                    self._clock.observe(
                        reading.exchange_at, reading.received_at, reading.request_rtt_ms, finished
                    )
                    self.metrics.exchange_minus_local_ms = (
                        reading.exchange_at - reading.received_at
                    ) / MILLISECOND
                    if first_or_restored:
                        self._repair_requested.set()
            await asyncio.sleep(self._options.clock.interval)

    async def _repair(self) -> None:
        _, tick = self._clock.read()
        status = self._clock.status(tick)
        if status.sample is None or status.health == "inconsistent":
            for runtime in self._runtime.values():
                runtime.recovery = "blocked"
            return
        cutoff = min(status.sample.exchange_at, status.sample.received_at)
        as_of = cutoff - timedelta(
            seconds=min(self._options.rest_settle_seconds, (cutoff - EPOCH).total_seconds())
        )
        generation = self._clock.generation
        for stream in self._streams.values():
            runtime = self._runtime[stream.series]
            if generation != self._clock.generation:
                runtime.recovery = "blocked"
                continue
            runtime.recovery = "running"
            try:
                more = await self._repair_series(
                    stream, as_of, status.sample.exchange_at, generation
                )
            except BinanceError as exc:
                runtime.recovery = "failed"
                self.metrics.recovery_failures += 1
                self.metrics.rest_errors += 1
                self._logger.warning(
                    "binance_stream_series_recovery_failed",
                    extra={"fields": {"stream": stream.name, "kind": type(exc).__name__}},
                )
            except (sqlite3.Error, OSError, CandleStoreError, ValidationError) as exc:
                runtime.recovery = "failed"
                self.metrics.persistence_failures += 1
                self._logger.error(
                    "binance_stream_checkpoint_failed",
                    extra={"fields": {"stream": stream.name, "kind": type(exc).__name__}},
                )
            else:
                if runtime.recovery == "running":
                    runtime.recovery = "pending" if more else "idle"
                if more:
                    self._repair_requested.set()

    async def _repair_series(
        self, stream: KlineStream, as_of: datetime, checked_at: datetime, generation: int
    ) -> bool:
        interval = stream.interval
        series = stream.series
        duration = interval.duration_ms
        stop = interval.floor((as_of - EPOCH) // MILLISECOND)
        gap = await _storage_call(
            self._store.due_gap,
            series,
            checked_at
            - timedelta(
                seconds=min(
                    self._options.supervision_interval, (checked_at - EPOCH).total_seconds()
                )
            ),
            observed_at=checked_at,
        )
        if gap is not None:
            start, end, previous_check = gap
            if end <= EPOCH + stop * MILLISECOND:
                await self._recover_range(
                    stream, as_of, start, end, checked_at, generation, previous_check
                )
        checkpoint = await _storage_call(self._store.checkpoint, series)
        if checkpoint is None:
            anchor = self._first_connection_at
            assert anchor is not None
            anchor = min(anchor, as_of, self._earliest_open.get(stream.name, anchor))
            existing = self._existing[stream.name]
            if existing is not None:
                anchor = min(anchor, existing + duration * MILLISECOND)
            first = interval.floor((anchor - EPOCH) // MILLISECOND)
            cursor = max(interval.ceil(0), first - self._options.initial_candles * duration)
            await _storage_call(
                self._store.initialize_checkpoint, series, EPOCH + cursor * MILLISECOND
            )
        else:
            cursor = (checkpoint - EPOCH) // MILLISECOND
        if cursor >= stop:
            return False
        page_stop = min(stop, cursor + _PAGE_SIZE * duration)
        recorded = await self._recover_range(
            stream,
            as_of,
            EPOCH + cursor * MILLISECOND,
            EPOCH + page_stop * MILLISECOND,
            checked_at,
            generation,
        )
        return recorded and page_stop < stop

    async def _recover_range(
        self,
        stream: KlineStream,
        as_of: datetime,
        start: datetime,
        end: datetime,
        checked_at: datetime,
        generation: int,
        previous_check: datetime | None = None,
    ) -> bool:
        interval = stream.interval
        runtime = self._runtime[stream.series]
        _, tick = self._clock.read()
        if (
            generation != self._clock.generation
            or self._clock.status(tick).health == "inconsistent"
        ):
            runtime.recovery = "blocked"
            return False
        page = await self._client.kline_page(
            stream.symbol,
            interval,
            start_ms=(start - EPOCH) // MILLISECOND,
            stop_ms=(end - EPOCH) // MILLISECOND,
            limit=_PAGE_SIZE,
            as_of=as_of,
        )
        available_at, tick = self._clock.read()
        if (
            generation != self._clock.generation
            or self._clock.status(tick).health == "inconsistent"
        ):
            runtime.recovery = "blocked"
            self.metrics.clock_rejections += len(page.candles)
            return False
        if any(candle.provenance.collected_at > available_at for candle in page.candles):
            self.metrics.clock_rejections += len(page.candles)
            runtime.temporal_rejection = True
            runtime.recovery = "blocked"
            return False
        if page.candles:
            runtime.processed = available_at
        observations = [
            OHLCVCandleV3.model_validate(
                candle.model_dump(exclude={"schema_version"})
                | {
                    "event_at": None,
                    "available_at": available_at,
                    "clock_qualified": self._clock.status(tick).health == "healthy",
                }
            )
            for candle in page.candles
        ]
        self.metrics.duplicates += page.duplicates
        if observations and not await self._persist(observations):
            runtime.recovery = "failed"
            return False
        stored = await _storage_call(
            self._store.read_series,
            *stream.series,
            start=start,
            end=end,
            limit=_PAGE_SIZE,
        )
        cursor = start
        missing: list[tuple[datetime, datetime]] = []
        for candle in stored:
            if candle.is_final:
                if cursor < candle.key.open_time:
                    missing.append((cursor, candle.key.open_time))
                cursor = candle.end_time
        if cursor < end:
            missing.append((cursor, end))
        _, tick = self._clock.read()
        if (
            generation != self._clock.generation
            or self._clock.status(tick).health == "inconsistent"
        ):
            runtime.recovery = "blocked"
            return False
        recorded = await _storage_call(
            self._store.record_coverage,
            stream.series,
            start,
            end,
            missing,
            checked_at,
            previous_check=previous_check,
        )
        if recorded and (previous_check is None or missing != [(start, end)]):
            if previous_check is None:
                self.metrics.gaps += len(missing)
            elif not missing:
                self.metrics.recovered_gap_ranges += 1
            for first, last in missing:
                self._logger.warning(
                    "binance_stream_gap",
                    extra={
                        "fields": {
                            "stream": stream.name,
                            "start": first.isoformat(),
                            "end": last.isoformat(),
                        }
                    },
                )
        return recorded

    def _series_status(
        self,
        stream: KlineStream,
        storage: SeriesStorage | None,
        clock: ClockStatus,
        tick: float,
    ) -> SeriesStatus:
        runtime = self._runtime[stream.series]
        age = None if runtime.received_tick is None else tick - runtime.received_tick
        recovery = runtime.recovery
        if recovery == "idle" and storage is not None and storage.pending_gap_ranges:
            recovery = "pending"
        latest_final = storage.latest_final_open if storage else None
        health: SeriesHealth
        if self.metrics.connection_state == "stopped":
            health = "stopped"
        elif clock.health == "inconsistent":
            health = "unavailable"
        elif self._connected_tick is None:
            health = "initializing"
        elif (
            self.metrics.connection_state != "connected"
            or (age is not None and age > self._options.series_silence)
            or (age is None and tick - self._connected_tick > self._options.series_silence)
        ):
            health = "unavailable"
        elif storage is None or storage.conflict_records or runtime.write_failed:
            health = "degraded"
        elif recovery in ("running", "pending"):
            health = "recovering"
        elif age is None or storage.checkpoint is None:
            health = "degraded" if recovery == "failed" else "initializing"
        elif (
            recovery in ("failed", "blocked")
            or clock.health != "healthy"
            or runtime.temporal_rejection
            or latest_final is None
            or (
                clock.sample is not None
                and (clock.sample.exchange_at - latest_final).total_seconds()
                > 2 * stream.interval.duration_ms / 1_000 + self._options.rest_settle_seconds
            )
            or (
                runtime.raw_delay_ms is not None
                and runtime.raw_delay_ms > self._options.series_silence * 1_000
            )
        ):
            health = "degraded"
        else:
            health = "healthy"
        return SeriesStatus(
            stream.series,
            health,
            runtime.last_event,
            runtime.received,
            runtime.processed,
            runtime.persisted,
            runtime.persisted,
            latest_final,
            runtime.raw_delay_ms,
            age,
            storage.checkpoint if storage else None,
            storage.pending_gap_ranges if storage else None,
            storage.conflict_records if storage else None,
            recovery,
        )

    async def _status_loop(self) -> None:
        while True:
            await self._report()
            await asyncio.sleep(self._options.supervision_interval)

    async def _report(self) -> None:
        keys = tuple(self._runtime)
        try:
            storage = await _storage_call(self._store.series_storage, keys)
            storage_bytes = await _storage_call(self._store.storage_bytes)
        except sqlite3.Error, OSError, ValueError:
            storage, storage_bytes = {}, None
        wall, tick = self._clock.read()
        cpu = process_time()
        prior = self._reports_since
        events, persisted = self.metrics.events_received, self.metrics.persisted
        self._reports_since = tick, cpu, events, persisted
        elapsed = tick - prior[0] if prior else 0.0
        clock = self._clock.status(tick)
        self.last_status = OperationalStatus(
            wall,
            clock,
            self.metrics.connection_state,
            tuple(
                self._series_status(stream, storage.get(stream.series), clock, tick)
                for stream in self._streams.values()
            ),
            {key: value for key, value in asdict(self.metrics).items() if type(value) is int},
            (events - prior[2]) / elapsed if prior and elapsed > 0 else None,
            (persisted - prior[3]) / elapsed if prior and elapsed > 0 else None,
            self._last_processing_ms,
            self._last_persistence_ms,
            (cpu - prior[1]) / elapsed * 100 if prior and elapsed > 0 else None,
            resident_memory_bytes(),
            self._queue.qsize(),
            self._queue.maxsize,
            self._queue_peak,
            storage_bytes,
            bool(storage),
        )
        fields = json.loads(json.dumps(asdict(self.last_status), default=datetime.isoformat))
        self._logger.info(
            "binance_stream_metrics",
            extra={"fields": fields},
        )
