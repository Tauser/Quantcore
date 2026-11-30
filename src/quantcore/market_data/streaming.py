"""Continuous Binance Spot collection with SQLite-backed REST recovery."""

import asyncio
import json
import sqlite3
from collections.abc import Callable, Sequence
from contextlib import AbstractAsyncContextManager
from dataclasses import asdict, dataclass
from datetime import UTC, datetime, timedelta
from logging import Logger
from math import isfinite
from random import uniform
from typing import Protocol

from pydantic import ValidationError
from websockets.asyncio.client import connect
from websockets.exceptions import InvalidStatus, WebSocketException

from quantcore.domain.ohlcv import OHLCVCandleV2
from quantcore.market_data.binance import (
    EPOCH,
    MILLISECOND,
    BinanceDataError,
    BinanceError,
    BinanceSpotClient,
    RestRateLimiter,
)
from quantcore.market_data.sqlite import CandleStoreError, ObservationWrite, SQLiteCandleStore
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
    ) -> None:
        self._streams = {stream.name: stream for stream in streams}
        if not 1 <= len(streams) <= MAX_STREAMS or len(streams) != len(self._streams):
            raise ValueError("configure 1 to 1024 distinct Binance kline streams")
        self._client = client
        self._store = store
        self._logger = logger
        self._options = options
        self._connect = connector or self._open
        self._limiter = connection_limiter
        self._now = now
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
            for name, stream in self._streams.items():
                if stop.is_set():
                    return
                self._existing[name] = await _storage_call(
                    self._store.latest_final_open, stream.series
                )
            async with asyncio.TaskGroup() as group:
                consumer = group.create_task(self._consume())
                receiver = group.create_task(self._connections())
                repair = group.create_task(self._supervise())
                try:
                    await stop.wait()
                finally:
                    receiver.cancel()
                    repair.cancel()
                    await asyncio.gather(receiver, repair, return_exceptions=True)
                    if not consumer.done() and not consumer.cancelling():
                        await self._queue.join()
                    consumer.cancel()
        finally:
            self.metrics.connection_state = "stopped"
            self._report()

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
                received_at = self._now()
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
        if self._first_connection_at is None:
            self._first_connection_at = received_at
        self._repair_requested.set()
        while True:
            async with asyncio.timeout(self._options.receive_timeout):
                message = await socket.recv()
            received_at = self._now()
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
        except TimeoutError:
            raise _RestartConnection("Binance event queue is saturated") from None

    async def _consume(self) -> None:
        while True:
            receipt = await self._queue.get()
            batch = [receipt]
            while len(batch) < 64 and not self._queue.empty():
                batch.append(self._queue.get_nowait())
            try:
                observations: list[OHLCVCandleV2] = []
                for receipt in batch:
                    try:
                        observations.append(receipt.observation(self._now()))
                    except ValidationError:
                        self.metrics.invalid_events += 1
                if observations and not await self._persist(observations):
                    self._repair_requested.set()
            finally:
                for _ in batch:
                    self._queue.task_done()

    async def _persist(self, observations: Sequence[OHLCVCandleV2]) -> bool:
        try:
            results = await _storage_call(self._store.write_observations, observations)
        except (OSError, sqlite3.Error, CandleStoreError, ValidationError) as exc:
            self.metrics.persistence_failures += 1
            self._logger.error(
                "binance_stream_persistence_failed",
                extra={"fields": {"kind": type(exc).__name__}},
            )
            return False
        for candle, result in zip(observations, results, strict=True):
            self._record(candle, result)
        return True

    def _record(self, candle: OHLCVCandleV2, result: ObservationWrite) -> None:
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
            self._report()
            if self._first_connection_at is not None:
                try:
                    await self._repair()
                except BinanceError as exc:
                    self.metrics.recovery_failures += 1
                    self._logger.warning(
                        "binance_stream_recovery_failed",
                        extra={"fields": {"kind": type(exc).__name__}},
                    )
                except (sqlite3.Error, OSError, CandleStoreError, ValidationError) as exc:
                    self.metrics.persistence_failures += 1
                    self._logger.error(
                        "binance_stream_checkpoint_failed",
                        extra={"fields": {"kind": type(exc).__name__}},
                    )
            try:
                async with asyncio.timeout(self._options.supervision_interval):
                    await self._repair_requested.wait()
            except TimeoutError:
                pass
            self._repair_requested.clear()

    async def _repair(self) -> None:
        exchange, received = await self._client.server_clock()
        self.metrics.exchange_minus_local_ms = (exchange - received) / MILLISECOND
        cutoff = min(exchange, received)
        as_of = cutoff - timedelta(
            seconds=min(self._options.rest_settle_seconds, (cutoff - EPOCH).total_seconds())
        )
        for stream in self._streams.values():
            try:
                more = await self._repair_series(stream, as_of)
            except BinanceError as exc:
                self.metrics.recovery_failures += 1
                self._logger.warning(
                    "binance_stream_series_recovery_failed",
                    extra={"fields": {"stream": stream.name, "kind": type(exc).__name__}},
                )
            else:
                if more:
                    self._repair_requested.set()

    async def _repair_series(self, stream: KlineStream, as_of: datetime) -> bool:
        interval = stream.interval
        series = stream.series
        duration = interval.duration_ms
        stop = interval.floor((as_of - EPOCH) // MILLISECOND)
        checked_at = self._now()
        gap = await _storage_call(
            self._store.due_gap,
            series,
            checked_at
            - timedelta(
                seconds=min(
                    self._options.supervision_interval, (checked_at - EPOCH).total_seconds()
                )
            ),
        )
        if gap is not None:
            start, end, previous_check = gap
            if end <= EPOCH + stop * MILLISECOND:
                await self._recover_range(stream, as_of, start, end, checked_at, previous_check)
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
        )
        return recorded and page_stop < stop

    async def _recover_range(
        self,
        stream: KlineStream,
        as_of: datetime,
        start: datetime,
        end: datetime,
        checked_at: datetime,
        previous_check: datetime | None = None,
    ) -> bool:
        interval = stream.interval
        page = await self._client.kline_page(
            stream.symbol,
            interval,
            start_ms=(start - EPOCH) // MILLISECOND,
            stop_ms=(end - EPOCH) // MILLISECOND,
            limit=_PAGE_SIZE,
            as_of=as_of,
        )
        available_at = self._now()
        observations = [
            OHLCVCandleV2.model_validate(
                candle.model_dump(exclude={"schema_version"})
                | {"event_at": None, "available_at": available_at}
            )
            for candle in page.candles
        ]
        self.metrics.duplicates += page.duplicates
        if observations and not await self._persist(observations):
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

    def _report(self) -> None:
        self._logger.info(
            "binance_stream_metrics",
            extra={"fields": asdict(self.metrics) | {"queue_depth": self._queue.qsize()}},
        )
