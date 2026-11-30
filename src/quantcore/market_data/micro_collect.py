"""Bounded and independently supervised public microstructure streams."""

import asyncio
from collections.abc import Callable, Sequence
from dataclasses import asdict, dataclass
from json import dumps
from logging import Logger
from sqlite3 import Error as SQLiteError
from time import monotonic, process_time
from uuid import uuid4

from websockets.asyncio.client import connect
from websockets.exceptions import WebSocketException

from quantcore.domain.microstructure import (
    BookDelta,
    BookSnapshot,
    BookState,
    MicroInstrument,
    MicroObservation,
    TradeKind,
)
from quantcore.market_data.binance import BinanceDataError, BinanceError, RestRateLimiter
from quantcore.market_data.binance_micro import (
    BinanceMicroRest,
    Feed,
    MicroReceipt,
    observe,
    stream_observation,
)
from quantcore.market_data.futures_recovery import clock_release
from quantcore.market_data.micro_sqlite import SQLiteMicroStore
from quantcore.market_data.operational import resident_memory_bytes
from quantcore.market_data.order_book import BookInvalid, LocalBook
from quantcore.market_data.persistence import write_with_retry
from quantcore.market_data.streaming import Connector, FrameSocket, _storage_call

_CONNECTIONS = {"spot": RestRateLimiter(), "usd-m-futures": RestRateLimiter()}


@dataclass(frozen=True)
class MicroOptions:
    depth: int = 1000
    queue_size: int = 4096
    book_snapshot_seconds: int = 300
    futures_trade_seconds: int = 2
    trade_repair_seconds: int = 15
    metrics_seconds: int = 10
    receive_timeout: float = 15
    queue_timeout: float = 2

    def __post_init__(self) -> None:
        if (
            not 1 <= self.depth <= 5000
            or not 1 <= self.queue_size <= 65536
            or min(
                self.book_snapshot_seconds,
                self.futures_trade_seconds,
                self.trade_repair_seconds,
                self.metrics_seconds,
                self.receive_timeout,
                self.queue_timeout,
            )
            <= 0
        ):
            raise ValueError("invalid microstructure collector options")


@dataclass
class FeedMetrics:
    state: str = "initializing"
    frames: int = 0
    rest_received: int = 0
    inserted: int = 0
    duplicates: int = 0
    gaps: int = 0
    late: int = 0
    conflicts: int = 0
    invalid: int = 0
    reconnects: int = 0
    resynchronizations: int = 0
    backpressure: int = 0
    persistence_errors: int = 0
    queue_depth: int = 0
    queue_peak: int = 0
    book_update_id: int | None = None
    source_delay_ms: float | None = None
    processing_delay_ms: float | None = None
    last_disconnect_reason: str | None = None
    pending_trade_gap: tuple[int, int] | None = None


@dataclass(frozen=True)
class Delivery:
    frame: str | bytes
    receipt: MicroReceipt


class StreamEnd(Exception):
    """A stream must be reconnected before any further state is published."""


class MicroCollector:
    def __init__(
        self,
        rest: BinanceMicroRest,
        store: SQLiteMicroStore,
        instruments: Sequence[MicroInstrument],
        logger: Logger,
        *,
        options: MicroOptions | None = None,
        connector: Callable[[MicroInstrument, Feed], Connector] | None = None,
    ) -> None:
        self._rest, self._store, self._instruments, self._logger = rest, store, instruments, logger
        self._options = options or MicroOptions()
        self._connector = connector or self._connect
        self._clock = rest.clock
        self._writer = asyncio.Lock()
        if not instruments or len({item.symbol for item in instruments}) != len(instruments):
            raise ValueError("unique instruments are required")
        if any((item.market == "usd-m-futures") != rest.futures for item in instruments):
            raise ValueError("instrument market must match REST market")
        if rest.futures and self._options.depth not in (5, 10, 20, 50, 100, 500, 1000):
            raise ValueError("unsupported USD-M snapshot depth")
        self.metrics: dict[str, FeedMetrics] = {}

    def _connect(self, instrument: MicroInstrument, feed: Feed) -> Connector:
        if instrument.market == "spot":
            base = "wss://data-stream.binance.vision/ws"
        else:
            route = "public" if feed == "depth@100ms" else "market"
            base = f"wss://fstream.binance.com/{route}/ws"
        url = f"{base}/{instrument.symbol.lower()}@{feed}"
        return lambda: connect(
            url,
            max_queue=16,
            max_size=1_048_576,
            open_timeout=self._options.receive_timeout,
            close_timeout=3,
            ping_interval=None,
        )

    def _receipt(self) -> MicroReceipt:
        wall, tick = self._clock.read()
        token = self._clock.generation if self._clock.status(tick).health == "healthy" else None
        return MicroReceipt(wall, token)

    async def _write(
        self, rows: Sequence[MicroObservation], metrics: FeedMetrics, generation: int | None
    ) -> None:
        if not rows:
            return
        try:
            async with self._writer:
                result = await write_with_retry(
                    self._store.write_micro,
                    rows,
                    release=lambda: clock_release(self._clock, generation),
                )
        except OSError, SQLiteError:
            metrics.persistence_errors += 1
            raise
        metrics.inserted += result.inserted
        metrics.duplicates += result.duplicates
        metrics.gaps += result.gaps
        metrics.late += result.late
        metrics.conflicts += result.conflicts

    async def _read_socket(
        self, socket: FrameSocket, queue: asyncio.Queue[Delivery], metrics: FeedMetrics
    ) -> None:
        while True:
            try:
                async with asyncio.timeout(self._options.receive_timeout):
                    frame = await socket.recv()
            except TimeoutError:
                raise StreamEnd("source_silent") from None
            metrics.frames += 1
            receipt = self._receipt()
            try:
                async with asyncio.timeout(self._options.queue_timeout):
                    await queue.put(Delivery(frame, receipt))
            except TimeoutError:
                metrics.backpressure += 1
                raise StreamEnd("queue_saturated") from None
            metrics.queue_depth = queue.qsize()
            metrics.queue_peak = max(metrics.queue_peak, metrics.queue_depth)

    @staticmethod
    async def _next(
        queue: asyncio.Queue[Delivery], reader: asyncio.Task[None], metrics: FeedMetrics
    ) -> Delivery:
        if reader.done():
            reader.result()
        if queue.empty():
            receive = asyncio.create_task(queue.get())
            try:
                await asyncio.wait((receive, reader), return_when=asyncio.FIRST_COMPLETED)
                if reader.done():
                    reader.result()
                delivery = receive.result()
            finally:
                if not receive.done():
                    receive.cancel()
                    await asyncio.gather(receive, return_exceptions=True)
        else:
            delivery = queue.get_nowait()
        metrics.queue_depth = queue.qsize()
        return delivery

    async def _status(
        self, instrument: MicroInstrument, state: BookState, metrics: FeedMetrics
    ) -> None:
        receipt = self._receipt()
        row = observe(
            instrument,
            state,
            self._clock,
            receipt,
            transport="local",
            resource="book_state",
        )
        await self._write((row,), metrics, receipt.generation)
        metrics.state, metrics.book_update_id = state.state, state.update_id

    def _normalize(
        self,
        delivery: Delivery,
        instrument: MicroInstrument,
        feed: Feed,
        generation: str,
        metrics: FeedMetrics,
    ) -> MicroObservation:
        try:
            row = stream_observation(
                delivery.frame, instrument, feed, generation, delivery.receipt, self._clock
            )
        except BinanceDataError:
            metrics.invalid += 1
            raise
        if published := row.provenance.published_at:
            metrics.source_delay_ms = (
                delivery.receipt.received_at - published
            ).total_seconds() * 1000
        metrics.processing_delay_ms = (
            row.provenance.processed_at - delivery.receipt.received_at
        ).total_seconds() * 1000
        return row

    async def _book(
        self,
        instrument: MicroInstrument,
        generation: str,
        queue: asyncio.Queue[Delivery],
        reader: asyncio.Task[None],
        metrics: FeedMetrics,
    ) -> None:
        feed: Feed = "depth@100ms"
        await self._status(
            instrument,
            BookState(generation=generation, state="initializing", reason="waiting_for_bridge"),
            metrics,
        )
        first = await self._next(queue, reader, metrics)
        first_row = self._normalize(first, instrument, feed, generation, metrics)
        if not isinstance(first_row.data, BookDelta):
            raise AssertionError("depth feed must return a delta")

        snapshot_receipt = self._clock.qualified_generation()
        snapshot = await self._rest.depth(instrument, generation, self._options.depth)
        metrics.rest_received += 1
        if not isinstance(snapshot.data, BookSnapshot):
            raise AssertionError("depth endpoint must return a snapshot")
        if instrument.market == "spot" and snapshot.data.update_id < first_row.data.first_update_id:
            raise BookInvalid("snapshot_older_than_first_spot_delta")
        if reader.done():
            reader.result()
        book = LocalBook(instrument.market, snapshot.data)
        await self._write((snapshot,), metrics, snapshot_receipt)
        causal_chain = (
            snapshot.provenance.quality == "qualified"
            and self._clock.qualified_generation() == snapshot_receipt
        )
        batch = [first]
        async with asyncio.timeout(self._options.book_snapshot_seconds):
            while True:
                if queue.qsize() < 8:
                    await asyncio.sleep(0.2)
                while len(batch) < 32 and not queue.empty():
                    batch.append(await self._next(queue, reader, metrics))
                rows = []
                last_state = None
                for delivery in batch:
                    row = (
                        first_row
                        if delivery is first
                        else self._normalize(delivery, instrument, feed, generation, metrics)
                    )
                    if not isinstance(row.data, BookDelta):
                        raise AssertionError("depth feed must return a delta")
                    state = book.apply(row.data)
                    if state is None:
                        metrics.duplicates += 1
                        continue
                    causal_chain &= (
                        row.provenance.quality == "qualified"
                        and delivery.receipt.generation == snapshot_receipt
                    )
                    rows.append(row)
                    state_row = observe(
                        instrument,
                        state,
                        self._clock,
                        MicroReceipt(
                            delivery.receipt.received_at, snapshot_receipt if causal_chain else None
                        ),
                        transport="websocket",
                        resource=row.provenance.resource,
                        event=row.provenance.event_at,
                        published=row.provenance.published_at,
                    )
                    rows.append(state_row)
                    last_state = state
                await self._write(rows, metrics, snapshot_receipt)
                causal_chain &= self._clock.qualified_generation() == snapshot_receipt
                if last_state is not None:
                    if metrics.state != "synchronized":
                        metrics.resynchronizations += 1
                    metrics.state = last_state.state
                    metrics.book_update_id = last_state.update_id
                batch = [await self._next(queue, reader, metrics)]

    async def _live_trades(
        self,
        instrument: MicroInstrument,
        feed: Feed,
        generation: str,
        queue: asyncio.Queue[Delivery],
        reader: asyncio.Task[None],
        metrics: FeedMetrics,
    ) -> None:
        while True:
            first = await self._next(queue, reader, metrics)
            batch = [first]
            while len(batch) < 512 and not queue.empty():
                batch.append(await self._next(queue, reader, metrics))
            await self._write_trades(instrument, feed, generation, batch, metrics)
            metrics.state = "receiving"
            if queue.qsize() < 128:
                await asyncio.sleep(0.15)

    async def _write_trades(
        self,
        instrument: MicroInstrument,
        feed: Feed,
        generation: str,
        batch: list[Delivery],
        metrics: FeedMetrics,
    ) -> None:
        rows = []
        for delivery in batch:
            try:
                rows.append(self._normalize(delivery, instrument, feed, generation, metrics))
            except BinanceDataError:
                continue
        token = batch[0].receipt.generation
        if any(delivery.receipt.generation not in (token, None) for delivery in batch):
            token = None
        await self._write(rows, metrics, token)

    async def _stream(self, instrument: MicroInstrument, feed: Feed, metrics: FeedMetrics) -> None:
        delay = 1.0
        while True:
            generation = uuid4().hex
            queue: asyncio.Queue[Delivery] = asyncio.Queue(self._options.queue_size)
            ended = "stopped"
            invalid = False
            before = metrics.frames
            try:
                await _CONNECTIONS[instrument.market].acquire("micro_websocket", 0.2, 30)
                async with self._connector(instrument, feed)() as socket:
                    metrics.state = "connected"
                    reader = asyncio.create_task(self._read_socket(socket, queue, metrics))
                    try:
                        if feed == "depth@100ms":
                            await self._book(instrument, generation, queue, reader, metrics)
                        else:
                            async with asyncio.timeout(23 * 3600):
                                await self._live_trades(
                                    instrument, feed, generation, queue, reader, metrics
                                )
                    finally:
                        reader.cancel()
                        await asyncio.gather(reader, return_exceptions=True)
                        if feed != "depth@100ms":
                            while not queue.empty():
                                batch = [queue.get_nowait() for _ in range(min(queue.qsize(), 512))]
                                await self._write_trades(
                                    instrument, feed, generation, batch, metrics
                                )
            except BookInvalid as exc:
                ended = str(exc)
                invalid = True
                metrics.invalid += 1
                metrics.gaps += int(
                    ended
                    in ("snapshot_bridge_gap", "delta_gap", "snapshot_older_than_first_spot_delta")
                )
            except StreamEnd as exc:
                ended = str(exc)
                metrics.gaps += int(ended == "queue_saturated" and feed == "depth@100ms")
            except BinanceDataError:
                ended, invalid = "invalid_payload", True
            except TimeoutError:
                ended = "scheduled_snapshot" if feed == "depth@100ms" else "scheduled_rotation"
            except BinanceError, WebSocketException, OSError:
                ended = "connection_error"
            finally:
                metrics.queue_depth = 0
                metrics.state = ended
                metrics.last_disconnect_reason = ended
                if feed == "depth@100ms":
                    await self._status(
                        instrument,
                        BookState(
                            generation=generation,
                            state="invalid" if invalid else "disconnected",
                            reason=ended,
                        ),
                        metrics,
                    )
            metrics.reconnects += 1
            delay = 1 if metrics.frames > before else min(delay * 2, 60)
            await asyncio.sleep(delay)

    async def _trade_rest(
        self, instrument: MicroInstrument, kind: TradeKind, metrics: FeedMetrics
    ) -> None:
        recent_only = self._rest.futures and kind == "trade"
        seconds = (
            self._options.futures_trade_seconds
            if recent_only
            else self._options.trade_repair_seconds
        )
        after_gap = -1
        while True:
            try:
                high, gap = await _storage_call(
                    self._store.trade_progress, instrument, kind, after_gap=after_gap
                )
                if gap is not None:
                    after_gap = gap[0]
                metrics.pending_trade_gap = gap
                start = None if recent_only or high is None else gap[0] if gap else high + 1
                token = self._clock.qualified_generation()
                try:
                    rows = await self._rest.trades(instrument, kind, start=start)
                except BinanceError:
                    if start is None:
                        raise
                    rows = await self._rest.trades(instrument, kind)
                    metrics.state = "recent_only"
                else:
                    metrics.state = "available" if rows else "empty_response"
                metrics.rest_received += len(rows)
                await self._write(rows, metrics, token)
            except BinanceError:
                metrics.state = "source_error"
            await asyncio.sleep(seconds)

    async def _probe_clock(self) -> None:
        while True:
            try:
                await self._rest.probe()
            except BinanceError:
                self._clock.failed = True
            await asyncio.sleep(self._clock.options.interval)

    async def _report(self) -> None:
        previous = monotonic(), process_time(), await _storage_call(self._store.storage_bytes), 0, 0
        while True:
            await asyncio.sleep(self._options.metrics_seconds)
            stamp, cpu = monotonic(), process_time()
            size = await _storage_call(self._store.storage_bytes)
            frames = sum(item.frames + item.rest_received for item in self.metrics.values())
            writes = sum(item.inserted for item in self.metrics.values())
            elapsed = stamp - previous[0]
            self._logger.info(
                "microstructure_metrics %s",
                dumps(
                    {
                        "series": {key: asdict(value) for key, value in self.metrics.items()},
                        "received_per_second": (frames - previous[3]) / elapsed,
                        "inserted_per_second": (writes - previous[4]) / elapsed,
                        "cpu_percent_of_one_core": 100 * (cpu - previous[1]) / elapsed,
                        "resident_memory_bytes": resident_memory_bytes(),
                        "sqlite_bytes": size,
                        "sqlite_growth_bytes": size - previous[2],
                    },
                    sort_keys=True,
                ),
            )
            previous = stamp, cpu, size, frames, writes

    async def run(self, stop: asyncio.Event) -> dict[str, FeedMetrics]:
        await _storage_call(self._store.initialize_micro)
        try:
            await self._rest.probe()
        except BinanceError:
            self._clock.failed = True
        async with asyncio.TaskGroup() as group:
            workers = [group.create_task(self._probe_clock()), group.create_task(self._report())]
            for instrument in self._instruments:
                feeds: tuple[Feed, ...] = ("aggTrade", "depth@100ms")
                if instrument.market == "spot":
                    feeds = ("trade", *feeds)
                for feed in feeds:
                    metrics = self.metrics.setdefault(f"{instrument.symbol}:{feed}", FeedMetrics())
                    workers.append(group.create_task(self._stream(instrument, feed, metrics)))
                for kind in ("trade", "aggregate_trade"):
                    metrics = self.metrics.setdefault(
                        f"{instrument.symbol}:{kind}:rest", FeedMetrics()
                    )
                    workers.append(group.create_task(self._trade_rest(instrument, kind, metrics)))
            await stop.wait()
            for worker in workers:
                worker.cancel()
        return self.metrics
