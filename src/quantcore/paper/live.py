"""Real-time public candles for the paper engine, held in memory only (F7.1).

This is the one module of the package that touches the network, and only to *read*
public Binance Spot data: the kline WebSocket and the public kline REST page used to
fill a gap or to warm a window. There is no account endpoint, no credential and no order
route here. Nothing is written to disk: a candle lives in the engine's window and, as an
identity and a hash, in its journal.

Every closed candle is handed over with ``available_at`` set to the moment it was
received (never earlier than its close), which is what the simulator's single clock
needs. A candle that arrives after a reconnect is preceded by the REST candles missing
since the last one, in order, so a short outage is repaired without a gap.
"""

import asyncio
import json
import time
from collections import Counter
from collections.abc import AsyncIterator, Awaitable, Callable, Sequence
from contextlib import AbstractAsyncContextManager
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from typing import Protocol

from websockets.asyncio.client import connect
from websockets.exceptions import WebSocketException

from quantcore.domain.ohlcv import OHLCVCandleV3
from quantcore.market_data.binance import (
    EPOCH,
    MILLISECOND,
    BinanceDataError,
    BinanceError,
    BinanceSpotClient,
    SpotInterval,
    SpotSymbol,
)
from quantcore.market_data.websocket import (
    STREAM_URL,
    KlineStream,
    decode_frame,
    normalize_message,
)
from quantcore.paper.engine import IngestResult
from quantcore.quantitative.indicator_types import IndicatorBar


class BarSink(Protocol):
    """What the feed drives: one engine, or a fleet of them over the same candles."""

    def ingest(self, key: str, bar: IndicatorBar, *, decide: bool = True) -> IngestResult: ...

    def set_connected(self, connected: bool, note: str = "") -> None: ...


class FrameSocket(Protocol):
    async def send(self, message: str) -> None: ...

    async def recv(self) -> str | bytes: ...


type Connector = Callable[[], AbstractAsyncContextManager[FrameSocket]]


@dataclass(frozen=True, slots=True)
class Connection:
    connected: bool
    note: str


@dataclass(frozen=True, slots=True)
class Candle:
    key: str
    bar: IndicatorBar
    backfill: bool = False


type FeedEvent = Connection | Candle


def series_key(stream: KlineStream) -> str:
    venue, market, symbol, _ = stream.series
    return f"{venue}|{market}|{symbol}"


def _open() -> AbstractAsyncContextManager[FrameSocket]:
    return connect(
        STREAM_URL, ping_interval=None, open_timeout=15, close_timeout=5, max_size=16_384
    )


class LiveKlineFeed:
    """Closed candles of public Spot streams, with REST backfill after an outage."""

    def __init__(
        self,
        streams: Sequence[KlineStream],
        *,
        backfill: Callable[[KlineStream, datetime, datetime], Awaitable[Sequence[IndicatorBar]]]
        | None = None,
        connector: Connector = _open,
        now: Callable[[], datetime] = lambda: datetime.now(UTC),
        reconnect_delay: float = 2.0,
        receive_timeout: float = 60.0,
    ) -> None:
        if not streams:
            raise ValueError("configure at least one stream")
        self._streams = {stream.name: stream for stream in streams}
        self._backfill = backfill
        self._connect = connector
        self._now = now
        self._delay = reconnect_delay
        self._timeout = receive_timeout
        self._last: dict[str, datetime] = {}
        self.invalid_frames = 0
        self.reconnects = 0

    def seed_last(self, key: str, open_at: datetime) -> None:
        """Tell the feed the newest candle the account already holds for ``key``."""

        self._last[key] = open_at

    def _bar(self, received_at: datetime, payload: object) -> Candle | None:
        try:
            receipt = normalize_message(payload, self._streams, received_at)
        except BinanceDataError:
            self.invalid_frames += 1
            return None
        if receipt is None or not receipt.kline.final:
            return None
        kline = receipt.kline
        return Candle(
            series_key(receipt.stream),
            IndicatorBar(
                open_at=receipt.opening,
                end_at=receipt.end,
                available_at=max(received_at, receipt.end),
                open=kline.open,
                high=kline.high,
                low=kline.low,
                close=kline.close,
                base_volume=kline.volume,
                quote_volume=kline.quote_volume,
                reference=f"{receipt.stream.name}:{receipt.opening.isoformat()}",
            ),
        )

    async def stream(self, stop: asyncio.Event) -> AsyncIterator[FeedEvent]:
        """Yield connection changes and closed candles until ``stop`` is set."""

        while not stop.is_set():
            try:
                async with self._connect() as socket:
                    await socket.send(
                        json.dumps({"method": "SUBSCRIBE", "params": list(self._streams), "id": 1})
                    )
                    while not stop.is_set():
                        async with asyncio.timeout(self._timeout):
                            message = await socket.recv()
                        try:
                            payload = decode_frame(message)
                        except BinanceDataError:
                            self.invalid_frames += 1
                            continue
                        if isinstance(payload, dict) and ("id" in payload or "code" in payload):
                            if payload != {"result": None, "id": 1}:
                                raise BinanceDataError("subscription refused")
                            yield Connection(True, "subscribed")
                            continue
                        candle = self._bar(self._now(), payload)
                        if candle is None:
                            continue
                        for missing in await self._missing(candle):
                            yield missing
                        self._last[candle.key] = candle.bar.open_at
                        yield candle
            except (BinanceError, WebSocketException, OSError, TimeoutError) as exc:
                self.reconnects += 1
                yield Connection(False, type(exc).__name__)
            if not stop.is_set():
                await asyncio.sleep(self._delay)

    async def _missing(self, candle: Candle) -> list[Candle]:
        """Candles between the last one seen and ``candle``, from the public REST page."""

        last = self._last.get(candle.key)
        if last is None or self._backfill is None:
            return []
        step = candle.bar.end_at - candle.bar.open_at
        if candle.bar.open_at <= last + step:
            return []
        stream = next(s for s in self._streams.values() if series_key(s) == candle.key)
        found = await self._backfill(stream, last + step, candle.bar.open_at)
        # Repaired candles may not become available after the live one that exposed the
        # gap: the account has a single, non-decreasing clock.
        ceiling = candle.bar.available_at
        return [
            Candle(
                candle.key,
                b.model_copy(update={"available_at": max(b.end_at, min(b.available_at, ceiling))}),
                True,
            )
            for b in found
            if last < b.open_at < candle.bar.open_at
        ]


def bars_from_candles(candles: Sequence[OHLCVCandleV3], as_of: datetime) -> list[IndicatorBar]:
    """Closed REST candles as engine bars, available no earlier than ``as_of``."""

    bars = []
    for row in candles:
        if not row.is_final:
            continue
        stats = row.statistics
        bars.append(
            IndicatorBar(
                open_at=row.key.open_time,
                end_at=row.end_time,
                available_at=max(as_of, row.end_time),
                open=row.open,
                high=row.high,
                low=row.low,
                close=row.close,
                base_volume=row.volume,
                quote_volume=None if stats is None else stats.quote_volume,
                reference=f"rest:{row.key.open_time.isoformat()}",
            )
        )
    return bars


async def fetch_recent(
    client: BinanceSpotClient,
    symbol: SpotSymbol,
    interval: SpotInterval,
    count: int,
    now: datetime,
) -> list[IndicatorBar]:
    """The last ``count`` closed candles, read once into memory (never stored)."""

    stop_ms = interval.floor((now - EPOCH) // MILLISECOND)
    start_ms = stop_ms - interval.duration_ms * count
    page = await client.kline_page(
        symbol, interval, start_ms=start_ms, stop_ms=stop_ms, limit=min(count, 1000), as_of=now
    )
    return bars_from_candles(page.candles, now)


@dataclass(slots=True)
class RunStats:
    applied: int = 0
    ingest_ms: list[float] = field(default_factory=list)
    statuses: Counter[str] = field(default_factory=Counter)
    events: int = 0


async def run(
    engine: BarSink,
    feed: LiveKlineFeed,
    stop: asyncio.Event,
    *,
    limit: timedelta | None = None,
    on_event: Callable[[FeedEvent, str], None] | None = None,
) -> RunStats:
    """Pump the feed into the engine until stopped.

    A connection change reaches the data guard at once, so decisions stop while the
    socket is down. Backfilled candles are applied without deciding.
    """

    started = time.monotonic()
    stats = RunStats()
    async for event in feed.stream(stop):
        stats.events += 1
        if isinstance(event, Connection):
            engine.set_connected(event.connected, event.note)
            status = event.note
        else:
            begun = time.perf_counter()
            result = engine.ingest(event.key, event.bar, decide=not event.backfill)
            stats.ingest_ms.append((time.perf_counter() - begun) * 1000)
            stats.applied += result.processed
            status = result.status
        stats.statuses[status] += 1
        if on_event:
            on_event(event, status)
        if limit is not None and time.monotonic() - started >= limit.total_seconds():
            stop.set()
    return stats
