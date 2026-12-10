"""Public Binance Spot market data for the panel, held in memory only (F10.1, ADR 0012).

Reads on demand through the existing public REST client and kline WebSocket. There is no
credential, account endpoint or order route here, and nothing is written to disk: the only
cache is the symbol catalogue and the last few seconds of the watchlist, both in memory.
"""

import asyncio
import json
from collections.abc import AsyncIterator, Callable, Sequence
from contextlib import AbstractAsyncContextManager
from dataclasses import dataclass
from datetime import UTC, datetime
from logging import Logger
from time import monotonic
from typing import Protocol

import httpx
from pydantic import BaseModel, ConfigDict, Field, TypeAdapter, ValidationError
from websockets.asyncio.client import connect
from websockets.exceptions import WebSocketException

from quantcore.domain.ohlcv import ExactDecimal, NonnegativeVolume, OHLCVCandleV3, PositivePrice
from quantcore.market_data.binance import (
    EPOCH,
    MILLISECOND,
    BinanceDataError,
    BinanceError,
    BinanceSpotClient,
    SpotInterval,
    SpotSymbol,
)
from quantcore.market_data.futures_view import Connector as FuturesConnector
from quantcore.market_data.futures_view import FuturesView
from quantcore.market_data.websocket import (
    STREAM_URL,
    KlineStream,
    decode_frame,
    normalize_message,
)
from quantcore.settings import BinanceSettings

TICKER_RESOURCE = "/api/v3/ticker/24hr"
DEPTH_RESOURCE = "/api/v3/depth"
TRADES_RESOURCE = "/api/v3/trades"
MAX_CANDLES = 1000
MAX_WATCHLIST = 20  # the cheapest request-weight band of the 24 h ticker
DEPTH_LIMITS = (5, 10, 20, 50, 100)
MAX_TRADES = 500
SYMBOLS_TTL = 3600.0
SCREENER_TTL = 60.0  # the all-symbols ticker costs 80 weight
# Interactive reads would stall behind the collectors' conservative budget; this is still
# well under the venue's 6000 per minute, and a 429 cools every client of the process down.
VIEW_WEIGHT_PER_MINUTE = 2400
TICKER_TTL = 2.0


class UnknownSymbol(ValueError):
    """The symbol is not trading on Binance Spot."""


class _Wire(BaseModel):
    model_config = ConfigDict(frozen=True, strict=True, hide_input_in_errors=True)


class Ticker(_Wire):
    source_symbol: str = Field(alias="symbol")
    last: PositivePrice = Field(alias="lastPrice")
    change: ExactDecimal = Field(alias="priceChange")
    change_percent: ExactDecimal = Field(alias="priceChangePercent")
    high: NonnegativeVolume = Field(alias="highPrice")
    low: NonnegativeVolume = Field(alias="lowPrice")
    volume: NonnegativeVolume
    quote_volume: NonnegativeVolume = Field(alias="quoteVolume")


class Depth(BaseModel):
    model_config = ConfigDict(frozen=True, hide_input_in_errors=True)

    last_update_id: int = Field(alias="lastUpdateId", ge=0)
    bids: tuple[tuple[PositivePrice, NonnegativeVolume], ...]
    asks: tuple[tuple[PositivePrice, NonnegativeVolume], ...]


class PublicTrade(_Wire):
    trade_id: int = Field(alias="id", ge=0)
    price: PositivePrice
    quantity: NonnegativeVolume = Field(alias="qty")
    time_ms: int = Field(alias="time", ge=0)
    buyer_is_maker: bool = Field(alias="isBuyerMaker")


class _Aggregate(_Wire):
    time_ms: int = Field(alias="T", ge=0)
    price: PositivePrice = Field(alias="p")
    quantity: NonnegativeVolume = Field(alias="q")
    buyer_is_maker: bool = Field(alias="m")


_AGGREGATE = TypeAdapter(_Aggregate)
_TICKERS = TypeAdapter(list[Ticker])
_ROWS = TypeAdapter(list[dict[str, object]])
_TRADES = TypeAdapter(list[PublicTrade])


class _ViewClient(BinanceSpotClient):
    """The Spot client plus the read-only resources the panel shows."""

    async def public(
        self, resource: str, params: dict[str, str | int], *, weight: int
    ) -> tuple[object, datetime]:
        payload, received_at, _ = await self._request(
            resource, params, spacing=weight * 60 / self._settings.weight_per_minute
        )
        return payload, received_at


class FrameSocket(Protocol):
    async def send(self, message: str) -> None: ...

    async def recv(self) -> str | bytes: ...


type Connector = Callable[[], AbstractAsyncContextManager[FrameSocket]]


def _open() -> AbstractAsyncContextManager[FrameSocket]:
    return connect(
        STREAM_URL, ping_interval=None, open_timeout=15, close_timeout=5, max_size=16_384
    )


@dataclass(frozen=True, slots=True)
class Status:
    connected: bool


@dataclass(frozen=True, slots=True)
class LiveCandle:
    """The forming or just closed candle, as the exchange sent it."""

    open_at: datetime
    end_at: datetime
    open: str
    high: str
    low: str
    close: str
    volume: str
    quote_volume: str
    trades: int
    final: bool


@dataclass(frozen=True, slots=True)
class BookView:
    bids: list[list[str]]
    asks: list[list[str]]


@dataclass(frozen=True, slots=True)
class AggressorTrade:
    at: datetime
    price: str
    quantity: str
    buyer_is_maker: bool  # true: the aggressor sold


class LiveMarket:
    def __init__(
        self,
        settings: BinanceSettings,
        logger: Logger,
        *,
        transport: httpx.AsyncBaseTransport | None = None,
        connector: Connector = _open,
        now: Callable[[], datetime] = lambda: datetime.now(UTC),
        reconnect_delay: float = 2.0,
        receive_timeout: float = 60.0,
        futures_connector: FuturesConnector | None = None,
    ) -> None:
        view = settings.model_copy(
            update={"weight_per_minute": max(settings.weight_per_minute, VIEW_WEIGHT_PER_MINUTE)}
        )
        self._client = _ViewClient(view, logger, transport=transport)
        self._connect = connector
        self._now = now
        self._delay = reconnect_delay
        self._timeout = receive_timeout
        self._symbols: dict[str, SpotSymbol] = {}
        self._symbols_at = 0.0
        self._symbols_lock = asyncio.Lock()
        self._tickers: dict[tuple[str, ...], tuple[float, tuple[Ticker, ...]]] = {}
        self._board: tuple[float, tuple[Ticker, ...]] | None = None
        self._board_lock = asyncio.Lock()
        options: dict[str, FuturesConnector] = (
            {} if futures_connector is None else {"connector": futures_connector}
        )
        self.futures = FuturesView(
            settings, logger, transport=transport, reconnect_delay=reconnect_delay, **options
        )

    async def close(self) -> None:
        await self._client.__aexit__(None, None, None)
        await self.futures.close()

    async def symbols(self) -> dict[str, SpotSymbol]:
        """Trading Spot symbols keyed by ``BASE/QUOTE``."""

        async with self._symbols_lock:
            if not self._symbols or monotonic() - self._symbols_at > SYMBOLS_TTL:
                listed = await self._client.list_symbols()
                self._symbols = {
                    s.canonical_symbol: s for s in listed if s.canonical_symbol is not None
                }
                self._symbols_at = monotonic()
        return self._symbols

    async def symbol(self, canonical: str) -> SpotSymbol:
        found = (await self.symbols()).get(canonical)
        if found is None:
            raise UnknownSymbol("unknown Binance Spot symbol")
        return found

    async def candles(
        self,
        symbol: SpotSymbol,
        interval: SpotInterval,
        *,
        limit: int,
        before: datetime | None = None,
    ) -> tuple[OHLCVCandleV3, ...]:
        """The latest candles, the forming one included, or the ones opening before ``before``."""

        if not 1 <= limit <= MAX_CANDLES:
            raise ValueError("candle limit out of range")
        now = self._now()
        if before is None:
            stop_ms = interval.floor((now - EPOCH) // MILLISECOND) + interval.duration_ms
        else:
            stop_ms = interval.ceil((min(before, now) - EPOCH) // MILLISECOND)
        start_ms = max(0, stop_ms - interval.duration_ms * limit)
        if start_ms >= stop_ms:
            return ()
        page = await self._client.kline_page(
            symbol, interval, start_ms=start_ms, stop_ms=stop_ms, limit=limit, as_of=now
        )
        return page.candles

    async def tickers(self, symbols: Sequence[SpotSymbol]) -> tuple[Ticker, ...]:
        names = tuple(sorted({s.source_symbol for s in symbols}))
        if not 1 <= len(names) <= MAX_WATCHLIST:
            raise ValueError("watchlist size out of range")
        cached = self._tickers.get(names)
        if cached is not None and monotonic() - cached[0] < TICKER_TTL:
            return cached[1]
        payload, _ = await self._client.public(
            TICKER_RESOURCE, {"symbols": json.dumps(names, separators=(",", ":"))}, weight=2
        )
        try:
            rows = tuple(_TICKERS.validate_python(payload))
        except ValidationError:
            raise BinanceDataError("invalid Binance ticker payload") from None
        if len(self._tickers) >= 32:
            self._tickers.clear()
        self._tickers[names] = (monotonic(), rows)
        return rows

    async def board(self) -> tuple[Ticker, ...]:
        """The 24 h ticker of every listed symbol, for the screener."""

        async with self._board_lock:
            if self._board is None or monotonic() - self._board[0] > SCREENER_TTL:
                payload, _ = await self._client.public(TICKER_RESOURCE, {}, weight=80)
                try:
                    raw = _ROWS.validate_python(payload)
                except ValidationError:
                    raise BinanceDataError("invalid Binance ticker payload") from None
                rows = []
                for row in raw:
                    try:
                        rows.append(Ticker.model_validate(row))
                    except ValidationError:
                        continue  # delisted symbols report zero prices
                self._board = (monotonic(), tuple(rows))
        return self._board[1]

    async def depth(self, symbol: SpotSymbol, *, limit: int) -> tuple[Depth, datetime]:
        if limit not in DEPTH_LIMITS:
            raise ValueError("unsupported depth limit")
        payload, received_at = await self._client.public(
            DEPTH_RESOURCE, {"symbol": symbol.source_symbol, "limit": limit}, weight=5
        )
        try:
            return Depth.model_validate(payload), received_at
        except ValidationError:
            raise BinanceDataError("invalid Binance depth payload") from None

    async def trades(self, symbol: SpotSymbol, *, limit: int) -> tuple[PublicTrade, ...]:
        if not 1 <= limit <= MAX_TRADES:
            raise ValueError("trade limit out of range")
        payload, _ = await self._client.public(
            TRADES_RESOURCE, {"symbol": symbol.source_symbol, "limit": limit}, weight=25
        )
        try:
            return tuple(_TRADES.validate_python(payload))
        except ValidationError:
            raise BinanceDataError("invalid Binance trades payload") from None

    async def flow(self, symbol: SpotSymbol) -> AsyncIterator[Status | BookView | AggressorTrade]:
        """The top of the book once a second and every aggregated trade."""

        lower = symbol.source_symbol.lower()
        book, tape = f"{lower}@depth20", f"{lower}@aggTrade"
        while True:
            try:
                async with self._connect() as socket:
                    await socket.send(
                        json.dumps({"method": "SUBSCRIBE", "params": [book, tape], "id": 1})
                    )
                    while True:
                        async with asyncio.timeout(self._timeout):
                            message = await socket.recv()
                        payload = decode_frame(message)
                        if isinstance(payload, dict) and ("id" in payload or "code" in payload):
                            if payload != {"result": None, "id": 1}:
                                raise BinanceDataError("subscription refused")
                            yield Status(True)
                            continue
                        yield _flow_event(payload, book, tape)
            except BinanceError, WebSocketException, OSError, TimeoutError:
                pass
            yield Status(False)
            await asyncio.sleep(self._delay)

    async def stream(
        self, symbol: SpotSymbol, interval: SpotInterval
    ) -> AsyncIterator[Status | LiveCandle]:
        """Candle updates until the consumer stops; reconnects on its own."""

        subscription = KlineStream(symbol, interval)
        streams = {subscription.name: subscription}
        while True:
            try:
                async with self._connect() as socket:
                    await socket.send(
                        json.dumps({"method": "SUBSCRIBE", "params": list(streams), "id": 1})
                    )
                    while True:
                        async with asyncio.timeout(self._timeout):
                            message = await socket.recv()
                        payload = decode_frame(message)
                        if isinstance(payload, dict) and ("id" in payload or "code" in payload):
                            if payload != {"result": None, "id": 1}:
                                raise BinanceDataError("subscription refused")
                            yield Status(True)
                            continue
                        received = normalize_message(payload, streams, self._now())
                        if received is None:  # server shutdown notice
                            break
                        k = received.kline
                        yield LiveCandle(
                            received.opening,
                            received.end,
                            str(k.open),
                            str(k.high),
                            str(k.low),
                            str(k.close),
                            str(k.volume),
                            str(k.quote_volume),
                            k.trades,
                            k.final,
                        )
            except BinanceError, WebSocketException, OSError, TimeoutError:
                pass
            yield Status(False)
            await asyncio.sleep(self._delay)


def _flow_event(payload: object, book: str, tape: str) -> BookView | AggressorTrade:
    try:
        assert isinstance(payload, dict)
        data = payload["data"]
        if payload["stream"] == book:
            depth = Depth.model_validate(data)
            return BookView(
                [[str(p), str(q)] for p, q in depth.bids],
                [[str(p), str(q)] for p, q in depth.asks],
            )
        assert payload["stream"] == tape and data["e"] == "aggTrade"
        trade = _AGGREGATE.validate_python(data)
        return AggressorTrade(
            EPOCH + MILLISECOND * trade.time_ms,
            str(trade.price),
            str(trade.quantity),
            trade.buyer_is_maker,
        )
    except AssertionError, KeyError, TypeError, OverflowError, ValidationError:
        raise BinanceDataError("invalid Binance flow payload") from None
