"""Live Binance Spot routes for the panel (F10.1). Read-only, memory only, never stored."""

import asyncio
from collections.abc import AsyncGenerator, AsyncIterator, Awaitable, Callable
from dataclasses import asdict
from datetime import datetime
from typing import Annotated, Any, Literal

from fastapi import APIRouter, Query, Request
from starlette.responses import StreamingResponse

from quantcore.api.errors import ApiError, invalid, not_found
from quantcore.api.metrics import Metrics
from quantcore.api.stream import SlotResponse, frame
from quantcore.market_data.binance import (
    BinanceDataError,
    BinanceRequestError,
    SpotInterval,
    SpotSymbol,
)
from quantcore.market_data.futures_view import Liquidation, NoPerpetual
from quantcore.market_data.live_view import (
    MAX_CANDLES,
    MAX_TRADES,
    MAX_WATCHLIST,
    AggressorTrade,
    BookView,
    LiveCandle,
    LiveMarket,
    Status,
    UnknownSymbol,
)

_NOTE = "public Binance Spot, held in memory only; not a point-in-time record"
HEARTBEAT_SECONDS = 10.0


async def upstream[T](call: Awaitable[T]) -> T:
    """Turn source failures into typed errors without echoing the source."""

    try:
        return await call
    except UnknownSymbol:
        raise not_found("symbol") from None
    except NoPerpetual:
        raise not_found("USD-M perpetual") from None
    except BinanceRequestError as exc:
        if exc.status in (418, 429):
            raise ApiError(503, "upstream_throttled", "the market source is throttling") from None
        raise ApiError(502, "upstream_unavailable", "the market source did not answer") from None
    except BinanceDataError:
        raise ApiError(502, "upstream_invalid", "the market source sent invalid data") from None


async def resolve(market: LiveMarket, symbol: str) -> SpotSymbol:
    if symbol.count("-") != 1:
        raise invalid("symbol is BASE-QUOTE")
    return await upstream(market.symbol(symbol.replace("-", "/").upper()))


def interval_of(name: str) -> SpotInterval:
    try:
        return SpotInterval.parse(name)
    except ValueError:
        raise invalid("unsupported interval") from None


def build_market_router(
    market: LiveMarket, metrics: Metrics, max_streams: int, heartbeat: float = HEARTBEAT_SECONDS
) -> APIRouter:
    router = APIRouter()

    @router.get("/market/symbols")
    async def symbols(
        quote: str | None = Query(default=None, max_length=12),
        search: str | None = Query(default=None, max_length=20),
        limit: Annotated[int, Query(ge=1, le=5000)] = 500,
    ) -> dict[str, Any]:
        wanted = None if quote is None else quote.upper()
        needle = None if search is None else search.upper().replace("-", "")
        rows = [
            {
                "symbol": f"{s.base_asset}-{s.quote_asset}",
                "base": s.base_asset,
                "quote": s.quote_asset,
            }
            for s in (await upstream(market.symbols())).values()
            if (wanted is None or s.quote_asset == wanted)
            and (needle is None or needle in s.source_symbol)
        ]
        return {"items": rows[:limit], "total": len(rows)}

    @router.get("/market/candles/{symbol}/{interval}")
    async def candles(
        symbol: str,
        interval: str,
        limit: Annotated[int, Query(ge=1, le=MAX_CANDLES)] = 500,
        before: datetime | None = None,
    ) -> dict[str, Any]:
        if before is not None and (before.tzinfo is None or before.year < 2000):
            raise invalid("before is a UTC timestamp after 2000")
        step = interval_of(interval)
        rows = await upstream(
            market.candles(await resolve(market, symbol), step, limit=limit, before=before)
        )
        return {
            "items": [
                {
                    "open_at": c.key.open_time.isoformat(),
                    "end_at": c.end_time.isoformat(),
                    "open": str(c.open),
                    "high": str(c.high),
                    "low": str(c.low),
                    "close": str(c.close),
                    "volume": str(c.volume),
                    "final": c.is_final,
                }
                for c in rows
            ],
            "note": _NOTE,
        }

    @router.get("/market/tickers")
    async def tickers(symbols: str = Query(max_length=600)) -> dict[str, Any]:
        names = symbols.split(",")
        if not 1 <= len(names) <= MAX_WATCHLIST:
            raise invalid(f"between 1 and {MAX_WATCHLIST} symbols")
        # One delisted pair must not take the quotes of all the others with it.
        found, unknown = [], []
        for name in names:
            try:
                found.append(await resolve(market, name))
            except ApiError as exc:
                if exc.status != 404:
                    raise
                unknown.append(name)
        if not found:
            return {"items": [], "unknown": unknown, "note": _NOTE}
        by_source = {s.source_symbol: f"{s.base_asset}-{s.quote_asset}" for s in found}
        rows = await upstream(market.tickers(found))
        return {
            "items": [
                {
                    "symbol": by_source.get(t.source_symbol, t.source_symbol),
                    **t.model_dump(mode="json", exclude={"source_symbol"}),
                }
                for t in rows
            ],
            "unknown": unknown,
            "note": _NOTE,
        }

    @router.get("/market/depth/{symbol}")
    async def depth(
        symbol: str,
        limit: Annotated[int, Query(ge=5, le=100)] = 20,
    ) -> dict[str, Any]:
        found = await resolve(market, symbol)
        if limit not in (5, 10, 20, 50, 100):
            raise invalid("depth limit is 5, 10, 20, 50 or 100")
        book, received_at = await upstream(market.depth(found, limit=limit))
        return {
            **book.model_dump(mode="json"),
            "received_at": received_at.isoformat(),
            "note": _NOTE,
        }

    @router.get("/market/trades/{symbol}")
    async def trades(
        symbol: str, limit: Annotated[int, Query(ge=1, le=MAX_TRADES)] = 100
    ) -> dict[str, Any]:
        rows = await upstream(market.trades(await resolve(market, symbol), limit=limit))
        return {"items": [t.model_dump(mode="json") for t in rows], "note": _NOTE}

    async def events(
        request: Request,
        updates: AsyncIterator[Any],
        encode: Callable[[Any], tuple[str, dict[str, Any]]],
    ) -> StreamingResponse:
        """Relay a source until the client leaves; holds one of the bounded stream slots."""

        if metrics.streams >= max_streams:
            raise ApiError(429, "too_many_streams", "too many open event streams")

        async def generate() -> AsyncIterator[str]:
            pending = asyncio.ensure_future(anext(updates))
            try:
                while not await request.is_disconnected():
                    done, _ = await asyncio.wait({pending}, timeout=heartbeat)
                    if not done:
                        yield ": heartbeat\n\n"
                        continue
                    update = pending.result()
                    pending = asyncio.ensure_future(anext(updates))
                    yield frame(*encode(update))
            finally:
                pending.cancel()
                await asyncio.gather(pending, return_exceptions=True)
                if isinstance(updates, AsyncGenerator):
                    await updates.aclose()

        return SlotResponse(
            metrics,
            generate(),
            media_type="text/event-stream",
            headers={"Cache-Control": "no-store"},
        )

    @router.get("/events/market/{symbol}/{interval}")
    async def market_stream(request: Request, symbol: str, interval: str) -> StreamingResponse:
        step = interval_of(interval)
        found = await resolve(market, symbol)

        def encode(update: LiveCandle | Status) -> tuple[str, dict[str, Any]]:
            if isinstance(update, Status):
                return "status", asdict(update)
            data = asdict(update)
            data["open_at"] = update.open_at.isoformat()
            data["end_at"] = update.end_at.isoformat()
            return "candle", data

        return await events(request, market.stream(found, step), encode)

    @router.get("/events/flow/{symbol}")
    async def flow_stream(request: Request, symbol: str) -> StreamingResponse:
        found = await resolve(market, symbol)

        def encode(update: Status | BookView | AggressorTrade) -> tuple[str, dict[str, Any]]:
            if isinstance(update, Status):
                return "status", asdict(update)
            if isinstance(update, BookView):
                return "book", asdict(update)
            return "trade", {**asdict(update), "at": update.at.isoformat()}

        return await events(request, market.flow(found), encode)

    @router.get("/events/liquidations/{symbol}")
    async def liquidation_stream(request: Request, symbol: str) -> StreamingResponse:
        found = await resolve(market, symbol)

        def encode(update: bool | Liquidation) -> tuple[str, dict[str, Any]]:
            if isinstance(update, bool):
                return "status", {"connected": update}
            return "liquidation", {**asdict(update), "at": update.at.isoformat()}

        return await events(request, market.futures.liquidations(found.source_symbol), encode)

    @router.get("/market/derivatives/{symbol}")
    async def derivatives(symbol: str) -> dict[str, Any]:
        found = await resolve(market, symbol)
        summary = await upstream(market.futures.summary(found.source_symbol))
        return {
            **summary,
            "note": "public USD-M perpetual, observation only; research only (ADR 0008)",
        }

    @router.get("/market/screener")
    async def screener(
        quote: str = Query(default="USDT", max_length=12),
        sort: Literal["gainers", "losers", "volume"] = "volume",
        min_volume: Annotated[int, Query(ge=0, le=10**12)] = 0,
        limit: Annotated[int, Query(ge=1, le=200)] = 50,
    ) -> dict[str, Any]:
        listed = {
            s.source_symbol: f"{s.base_asset}-{s.quote_asset}"
            for s in (await upstream(market.symbols())).values()
            if s.quote_asset == quote.upper()
        }
        rows = [
            t
            for t in await upstream(market.board())
            if t.source_symbol in listed and t.quote_volume >= min_volume
        ]
        key = {
            "gainers": lambda t: -t.change_percent,
            "losers": lambda t: t.change_percent,
            "volume": lambda t: -t.quote_volume,
        }[sort]
        return {
            "items": [
                {
                    "symbol": listed[t.source_symbol],
                    **t.model_dump(mode="json", exclude={"source_symbol"}),
                }
                for t in sorted(rows, key=key)[:limit]
            ],
            "note": _NOTE,
        }

    return router
