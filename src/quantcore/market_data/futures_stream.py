"""Supervised, bounded collection of routed Binance USD-M public streams."""

import asyncio
from collections.abc import Callable
from dataclasses import asdict, dataclass, field
from datetime import UTC, datetime, timedelta
from functools import partial
from json import dumps
from logging import Logger
from sqlite3 import Error as SQLiteError
from time import monotonic, process_time
from urllib.parse import quote

from pydantic import ValidationError
from websockets.asyncio.client import connect
from websockets.exceptions import WebSocketException

from quantcore.domain.futures import (
    CandleInterval,
    FundingRate,
    FuturesData,
    FuturesObservation,
    IndexPrice,
    Liquidation,
    MarkPrice,
    PerpetualInstrument,
)
from quantcore.market_data.binance import BinanceDataError, BinanceError, RestRateLimiter, _utc_ms
from quantcore.market_data.binance_futures import (
    FUNDING,
    OPEN_INTEREST_HISTORY,
    RATIOS,
    BinanceFuturesClient,
)
from quantcore.market_data.clock import ClockMonitor
from quantcore.market_data.futures_normalize import candle, observation, wire_object
from quantcore.market_data.futures_recovery import clock_release, recover_final_candles
from quantcore.market_data.futures_sqlite import SQLiteFuturesStore
from quantcore.market_data.operational import resident_memory_bytes
from quantcore.market_data.persistence import write_with_retry
from quantcore.market_data.streaming import Connector, StreamOptions, _storage_call
from quantcore.market_data.websocket import MAX_STREAMS, decode_frame

STREAM_URL = "wss://fstream.binance.com/market/stream"
_CONNECTION_LIMITER = RestRateLimiter()


@dataclass
class FuturesStreamMetrics:
    frames: int = 0
    persisted: int = 0
    duplicates: int = 0
    clock_unqualified: int = 0
    late: int = 0
    reconnects: int = 0
    invalid_frames: int = 0
    backpressure: int = 0
    clock_probe_failures: int = 0
    persistence_failures: int = 0
    queue_peak: int = 0
    rest_received: int = 0
    gaps: int = 0
    series_state: dict[str, str] = field(default_factory=dict)
    by_series: dict[str, int] = field(default_factory=dict)
    qualified_by_series: dict[str, int] = field(default_factory=dict)


@dataclass(frozen=True)
class Delivery:
    frame: str | bytes
    collected_at: datetime
    generation: int | None


def normalize_frame(
    delivery: Delivery,
    subscriptions: dict[str, PerpetualInstrument],
    interval: CandleInterval,
    clock: ClockMonitor,
) -> tuple[FuturesObservation, ...]:
    try:
        envelope = wire_object(decode_frame(delivery.frame))
        name = envelope["stream"]
        if not isinstance(name, str) or name not in subscriptions:
            raise BinanceDataError("unsubscribed Binance USD-M stream")
        instrument = subscriptions[name]
        row = wire_object(envelope["data"])
        event_type = row["e"]
        prefix = instrument.symbol.lower()
        published = _utc_ms(row["E"])
        event = published
        data: tuple[FuturesData, ...]
        if event_type == "kline" and name == f"{prefix}@kline_{interval}":
            bar = wire_object(row["k"])
            if (
                row.get("s") != instrument.symbol
                or bar.get("s") != instrument.symbol
                or (bar.get("i") != interval)
            ):
                raise BinanceDataError("mismatched Binance USD-M kline identity")
            fields = [bar[key] for key in ("t", "o", "h", "l", "c", "v", "T", "q")]
            if any(key in bar for key in ("n", "V", "Q")):
                fields.extend(bar[key] for key in ("n", "V", "Q"))
            item = candle(fields, interval, final=bar["x"])
            event = item.end_at if item.final else item.open_at
            data = (item,)
        elif event_type == "markPriceUpdate" and name == f"{prefix}@markPrice@1s":
            if row.get("s") != instrument.symbol:
                raise BinanceDataError("mismatched Binance USD-M mark price identity")
            prices = (
                MarkPrice.model_validate({"price": row["p"]}),
                IndexPrice.model_validate({"price": row["i"]}),
            )
            effective = row.get("T")
            if (
                row.get("r") in (None, "")
                or effective is None
                or (type(effective) is int and effective == 0)
            ):
                data = prices
            else:
                data = (
                    *prices,
                    FundingRate.model_validate(
                        {
                            "state": "announced",
                            "effective_at": _utc_ms(row["T"]),
                            "rate": row["r"],
                        }
                    ),
                )
        elif event_type == "forceOrder" and name == f"{prefix}@forceOrder":
            order = wire_object(row["o"])
            if order.get("s") != instrument.symbol or (
                type(row.get("st", 1)) is not int or row.get("st", 1) != 1
            ):
                raise BinanceDataError("mismatched Binance USD-M liquidation identity")
            event = _utc_ms(order["T"])
            data = (
                Liquidation.model_validate(
                    {
                        "order_side": order["S"],
                        "order_type": order["o"],
                        "time_in_force": order["f"],
                        "order_status": order["X"],
                        "base_quantity": order["q"],
                        "order_price": order["p"],
                        "average_price": order["ap"],
                        "last_filled_base": order["l"],
                        "filled_base": order["z"],
                    }
                ),
            )
        else:
            raise BinanceDataError("mismatched Binance USD-M stream type")
        return tuple(
            observation(
                instrument,
                item_data,
                "websocket",
                name,
                delivery.collected_at,
                clock,
                delivery.generation,
                event=event,
                published=published,
            )
            for item_data in data
        )
    except KeyError, RecursionError, ValidationError, OverflowError:
        raise BinanceDataError("invalid Binance USD-M WebSocket payload") from None


class FuturesCollector:
    def __init__(
        self,
        client: BinanceFuturesClient,
        store: SQLiteFuturesStore,
        instruments: tuple[PerpetualInstrument, ...],
        interval: CandleInterval,
        logger: Logger,
        *,
        options: StreamOptions | None = None,
        statistics_seconds: int | None = 300,
        funding_seconds: int | None = 300,
        metrics_seconds: int = 30,
        connector: Connector | None = None,
        now: Callable[[], datetime] = lambda: datetime.now(UTC),
        tick: Callable[[], float] = monotonic,
    ) -> None:
        self._client, self._store = client, store
        self._logger, self._interval = logger, interval
        self._options = options or StreamOptions()
        if metrics_seconds < 1:
            raise ValueError("metrics interval must be positive")
        self._metrics_seconds = metrics_seconds
        if statistics_seconds is not None and not 300 <= statistics_seconds <= 86400:
            raise ValueError("statistics polling interval must be 300 to 86400 seconds")
        if funding_seconds is not None and not 60 <= funding_seconds <= 86400:
            raise ValueError("funding polling interval must be 60 to 86400 seconds")
        self._instruments = instruments
        self._poll_intervals = {
            **{path: statistics_seconds for path in (OPEN_INTEREST_HISTORY, *RATIOS)},
            FUNDING: funding_seconds,
        }
        self._repair_signals = {item.symbol: asyncio.Event() for item in instruments}
        self._last_frame: dict[str, float] = {}
        self._connected = False
        self._writer = asyncio.Lock()
        symbols = {item.symbol for item in instruments}
        if len(symbols) != len(instruments) or not 1 <= len(symbols) * 3 <= MAX_STREAMS:
            raise ValueError("expected unique instruments within the USD-M stream limit")
        self._subscriptions = {
            f"{item.symbol.lower()}@{feed}": item
            for item in instruments
            for feed in (f"kline_{interval}", "markPrice@1s", "forceOrder")
        }
        url = f"{STREAM_URL}?streams=" + "/".join(
            quote(name, safe="@") for name in self._subscriptions
        )
        self._connector: Connector = connector or (
            lambda: connect(
                url,
                max_queue=self._options.frame_queue,
                max_size=1_048_576,
                open_timeout=self._options.receive_timeout,
                close_timeout=3,
                ping_interval=None,
            )
        )
        self._clock = ClockMonitor(self._options.clock, now, tick)
        self._queue: asyncio.Queue[Delivery | None] = asyncio.Queue(self._options.queue_size)
        self._watermarks: dict[str, datetime] = {}
        self.metrics = FuturesStreamMetrics()

    async def _probe(self) -> None:
        try:
            await self._client.probe(self._clock)
        except BinanceError:
            self._clock.failed = True
            self.metrics.clock_probe_failures += 1
            self._logger.warning("futures_clock_probe_failed")

    async def _supervise_clock(self) -> None:
        while True:
            await asyncio.sleep(self._clock.options.interval)
            await self._probe()

    async def _receive(self) -> None:
        delay = self._options.reconnect_initial
        while True:
            try:
                await _CONNECTION_LIMITER.acquire("usd-m-websocket", 1, 60)
                async with self._connector() as socket:
                    self._connected = True
                    self._last_frame.clear()
                    for signal in self._repair_signals.values():
                        signal.set()
                    # The venue closes connections at 24h. Rotate before that boundary.
                    async with asyncio.timeout(23 * 3600):
                        while True:
                            async with asyncio.timeout(self._options.receive_timeout):
                                frame = await socket.recv()
                            received, tick = self._clock.read()
                            generation = (
                                self._clock.generation
                                if self._clock.status(tick).health == "healthy"
                                else None
                            )
                            self.metrics.frames += 1
                            try:
                                async with asyncio.timeout(self._options.queue_timeout):
                                    await self._queue.put(Delivery(frame, received, generation))
                            except TimeoutError:
                                self.metrics.backpressure += 1
                                raise
                            self.metrics.queue_peak = max(
                                self.metrics.queue_peak, self._queue.qsize()
                            )
                            delay = self._options.reconnect_initial
            except WebSocketException, OSError, TimeoutError:
                self._connected = False
                self.metrics.reconnects += 1
                self._logger.warning("futures_websocket_reconnect")
                await asyncio.sleep(delay)
                delay = min(delay * 2, self._options.reconnect_max)

    async def _consume(self) -> None:
        while (delivery := await self._queue.get()) is not None:
            batch = [delivery]
            stopping = False
            while len(batch) < 64 and not self._queue.empty():
                queued = self._queue.get_nowait()
                if queued is None:
                    stopping = True
                    break
                batch.append(queued)
            rows: list[FuturesObservation] = []
            tokens: set[int] = set()
            for item in batch:
                try:
                    parsed = normalize_frame(item, self._subscriptions, self._interval, self._clock)
                except BinanceDataError:
                    self.metrics.invalid_frames += 1
                    continue
                self._last_frame[parsed[0].resource] = self._clock.tick()
                if item.generation is not None:
                    tokens.add(item.generation)
                for row in parsed:
                    self._record(row)
                rows.extend(parsed)
            if rows:
                token = tokens.pop() if len(tokens) == 1 else None
                try:
                    async with self._writer:
                        inserted = await write_with_retry(
                            self._store.write_futures,
                            rows,
                            release=partial(clock_release, self._clock, token),
                        )
                except OSError, SQLiteError, ValueError:
                    self.metrics.persistence_failures += 1
                    raise
                self.metrics.duplicates += len(rows) - inserted
                self.metrics.persisted += inserted
            if stopping:
                return

    def _record(self, row: FuturesObservation) -> None:
        stamp = row.event_at
        if stamp is not None and row.data.kind != "funding":
            previous = self._watermarks.get(row.resource, stamp)
            self.metrics.late += stamp < previous
            self._watermarks[row.resource] = max(previous, stamp)
        if row.temporal_status in ("clock_unqualified", "inconsistent_order"):
            self.metrics.clock_unqualified += 1
        name = f"{row.instrument.symbol}:{row.data.kind}"
        self.metrics.by_series[name] = self.metrics.by_series.get(name, 0) + 1
        if row.available_at is not None:
            count = self.metrics.qualified_by_series.get(name, 0)
            self.metrics.qualified_by_series[name] = count + 1

    async def _poll(self, instrument: PerpetualInstrument, resource: str, seconds: int) -> None:
        name = f"{instrument.symbol}:{resource}"
        since: datetime | None = None
        while True:
            try:
                cutoff = await self._client.probe(self._clock)
                overlap = timedelta(hours=24) if resource == FUNDING else timedelta(minutes=15)
                start = max(
                    (since or cutoff) - overlap,
                    cutoff - timedelta(days=29),
                )
                count = 0
                async for rows in self._client.history(
                    resource, instrument, start, cutoff, self._clock
                ):
                    generation = self._clock.qualified_generation()
                    async with self._writer:
                        inserted = await write_with_retry(
                            self._store.write_futures,
                            rows,
                            release=partial(clock_release, self._clock, generation),
                        )
                    count += len(rows)
                    self.metrics.persisted += inserted
                    self.metrics.duplicates += len(rows) - inserted
                self.metrics.rest_received += count
                self.metrics.series_state[name] = "available" if count else "empty_response"
                since = cutoff
            except BinanceError:
                self.metrics.series_state[name] = "source_error"
            except OSError, SQLiteError:
                self.metrics.persistence_failures += 1
                self.metrics.series_state[name] = "persistence_error"
            await asyncio.sleep(seconds)

    async def _repair(self, instrument: PerpetualInstrument) -> None:
        signal = self._repair_signals[instrument.symbol]
        name = f"{instrument.symbol}:final_candle_recovery"
        while True:
            signal.clear()
            try:
                cutoff = await self._client.probe(self._clock)
                received, inserted, gaps = await recover_final_candles(
                    self._client,
                    self._store,
                    instrument,
                    self._interval,
                    self._clock,
                    until=cutoff,
                    writer=self._writer,
                )
                self.metrics.rest_received += received
                self.metrics.persisted += inserted
                self.metrics.duplicates += received - inserted
                self.metrics.gaps += gaps
                self.metrics.series_state[name] = "gaps_observed" if gaps else "scanned"
            except BinanceError:
                self.metrics.series_state[name] = "source_error"
            except OSError, SQLiteError:
                self.metrics.persistence_failures += 1
                self.metrics.series_state[name] = "persistence_error"
            try:
                async with asyncio.timeout(self._options.supervision_interval):
                    await signal.wait()
            except TimeoutError:
                pass

    async def _report(self) -> None:
        started, cpu = monotonic(), process_time()
        size = await _storage_call(self._store.storage_bytes)
        while True:
            await asyncio.sleep(self._metrics_seconds)
            now = monotonic()
            current_size = await _storage_call(self._store.storage_bytes)
            for name in self._subscriptions:
                last = self._last_frame.get(name)
                active = (
                    last is not None and self._clock.tick() - last <= self._options.receive_timeout
                )
                self.metrics.series_state[name] = (
                    ("receiving" if active else "source_silent")
                    if self._connected
                    else "disconnected"
                )
            self._logger.info(
                "futures_metrics %s",
                dumps(
                    {
                        **asdict(self.metrics),
                        "frames_per_second": self.metrics.frames / max(now - started, 1e-6),
                        "persisted_per_second": self.metrics.persisted / max(now - started, 1e-6),
                        "queue_depth": self._queue.qsize(),
                        "sqlite_bytes": current_size,
                        "sqlite_growth_bytes": current_size - size,
                        "cpu_percent_of_one_core": 100
                        * (process_time() - cpu)
                        / max(now - started, 1e-6),
                        "resident_memory_bytes": resident_memory_bytes(),
                    },
                    sort_keys=True,
                ),
            )

    async def run(self, stop: asyncio.Event) -> FuturesStreamMetrics:
        await self._probe()
        async with asyncio.TaskGroup() as group:
            consumer = group.create_task(self._consume())
            producer = group.create_task(self._receive())
            clock = group.create_task(self._supervise_clock())
            supervision = [group.create_task(self._report())]
            for instrument in self._instruments:
                supervision.append(group.create_task(self._repair(instrument)))
                supervision.extend(
                    group.create_task(self._poll(instrument, path, seconds))
                    for path, seconds in self._poll_intervals.items()
                    if seconds is not None
                )
            await stop.wait()
            producer.cancel()
            clock.cancel()
            for task in supervision:
                task.cancel()
            await self._queue.put(None)
            await consumer
        return self.metrics
