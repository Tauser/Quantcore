"""Public USD-M perpetual readings for the panel, held in memory only (F10.4).

Shown for observation: USD-M stays research only (ADR 0008) and nothing here reaches
strategy, risk, backtest or paper. No credential, account endpoint or order route.
"""

import asyncio
from collections.abc import AsyncIterator, Callable
from contextlib import AbstractAsyncContextManager
from dataclasses import dataclass
from datetime import datetime
from logging import Logger
from time import monotonic
from typing import Any

import httpx
from pydantic import BaseModel, ConfigDict, Field, TypeAdapter, ValidationError
from websockets.asyncio.client import connect
from websockets.exceptions import WebSocketException

from quantcore.domain.ohlcv import ExactDecimal, NonnegativeVolume, PositivePrice
from quantcore.market_data.binance import (
    BinanceDataError,
    BinanceError,
    BinancePublicRest,
    BinanceRequestError,
    RestRateLimiter,
    _utc_ms,
)
from quantcore.market_data.binance_futures import (
    BASE_URL,
    FUNDING,
    OPEN_INTEREST,
    OPEN_INTEREST_HISTORY,
    PREMIUM_INDEX,
)
from quantcore.market_data.websocket import decode_frame
from quantcore.settings import BinanceSettings

STREAM_URL = "wss://fstream.binance.com/market/stream"
LONG_SHORT = "/futures/data/globalLongShortAccountRatio"
CACHE_TTL = 10.0
HISTORY_POINTS = 96  # eight hours of five-minute statistics
FUNDING_POINTS = 30


class NoPerpetual(ValueError):
    """The pair has no USD-M perpetual."""


class _Wire(BaseModel):
    model_config = ConfigDict(frozen=True, strict=True, hide_input_in_errors=True)


class _Premium(_Wire):
    symbol: str
    mark: PositivePrice = Field(alias="markPrice")
    index: PositivePrice = Field(alias="indexPrice")
    funding_rate: ExactDecimal = Field(alias="lastFundingRate")
    next_funding_ms: int = Field(alias="nextFundingTime", ge=0)


class _OpenInterest(_Wire):
    base: NonnegativeVolume = Field(alias="openInterest")


class _OpenInterestPoint(_Wire):
    time_ms: int = Field(alias="timestamp", ge=0)
    base: NonnegativeVolume = Field(alias="sumOpenInterest")
    notional: NonnegativeVolume = Field(alias="sumOpenInterestValue")


class _FundingPoint(_Wire):
    time_ms: int = Field(alias="fundingTime", ge=0)
    rate: ExactDecimal = Field(alias="fundingRate")


class _RatioPoint(_Wire):
    time_ms: int = Field(alias="timestamp", ge=0)
    ratio: NonnegativeVolume = Field(alias="longShortRatio")
    long: NonnegativeVolume = Field(alias="longAccount")
    short: NonnegativeVolume = Field(alias="shortAccount")


_OPEN_INTEREST_HISTORY = TypeAdapter(list[_OpenInterestPoint])
_FUNDING_HISTORY = TypeAdapter(list[_FundingPoint])
_RATIO_HISTORY = TypeAdapter(list[_RatioPoint])


@dataclass(frozen=True, slots=True)
class Liquidation:
    at: datetime
    side: str  # side of the forced order: SELL closes a long, BUY closes a short
    price: str
    quantity: str


class _Client(BinancePublicRest):
    async def public(self, path: str, params: dict[str, str | int]) -> object:
        # One request every 0.2 s keeps this view far below the venue's per-IP budgets.
        payload, _, _ = await self._request(path, params, spacing=0.2)
        return payload


type Connector = Callable[[str], AbstractAsyncContextManager[Any]]


def _open(url: str) -> AbstractAsyncContextManager[Any]:
    # Pings find a half-open socket: this stream may be silent for hours, so no read timeout.
    return connect(url, ping_interval=30, ping_timeout=30, open_timeout=15, max_size=16_384)


class FuturesView:
    def __init__(
        self,
        settings: BinanceSettings,
        logger: Logger,
        *,
        transport: httpx.AsyncBaseTransport | None = None,
        connector: Connector = _open,
        reconnect_delay: float = 2.0,
    ) -> None:
        self._client = _Client(
            settings, logger, base_url=BASE_URL, transport=transport, limiter=RestRateLimiter()
        )
        self._connect = connector
        self._delay = reconnect_delay
        self._cache: dict[str, tuple[float, dict[str, Any]]] = {}

    async def close(self) -> None:
        await self._client.__aexit__(None, None, None)

    async def summary(self, symbol: str) -> dict[str, Any]:
        """Mark, funding, open interest and long/short of one perpetual (``BTCUSDT``)."""

        cached = self._cache.get(symbol)
        if cached is not None and monotonic() - cached[0] < CACHE_TTL:
            return cached[1]
        try:
            premium_payload = await self._client.public(PREMIUM_INDEX, {"symbol": symbol})
        except BinanceRequestError as exc:
            if exc.status == 400:
                raise NoPerpetual("no USD-M perpetual for this pair") from None
            raise
        interest = await self._client.public(OPEN_INTEREST, {"symbol": symbol})
        history = await self._client.public(
            OPEN_INTEREST_HISTORY, {"symbol": symbol, "period": "5m", "limit": HISTORY_POINTS}
        )
        funding = await self._client.public(FUNDING, {"symbol": symbol, "limit": FUNDING_POINTS})
        ratios = await self._client.public(
            LONG_SHORT, {"symbol": symbol, "period": "5m", "limit": HISTORY_POINTS}
        )
        try:
            premium = _Premium.model_validate(premium_payload)
            if premium.symbol != symbol:
                raise BinanceDataError("mismatched Binance USD-M response symbol")
            result: dict[str, Any] = {
                "mark_price": str(premium.mark),
                "index_price": str(premium.index),
                "funding_rate": str(premium.funding_rate),
                "next_funding_at": _utc_ms(premium.next_funding_ms).isoformat(),
                "open_interest": str(_OpenInterest.model_validate(interest).base),
                "open_interest_history": [
                    {
                        "at": _utc_ms(p.time_ms).isoformat(),
                        "base": str(p.base),
                        "notional": str(p.notional),
                    }
                    for p in _OPEN_INTEREST_HISTORY.validate_python(history)
                ],
                "funding_history": [
                    {"at": _utc_ms(p.time_ms).isoformat(), "rate": str(p.rate)}
                    for p in _FUNDING_HISTORY.validate_python(funding)
                ],
                "long_short": [
                    {
                        "at": _utc_ms(p.time_ms).isoformat(),
                        "ratio": str(p.ratio),
                        "long": str(p.long),
                        "short": str(p.short),
                    }
                    for p in _RATIO_HISTORY.validate_python(ratios)
                ],
            }
        except ValidationError:
            raise BinanceDataError("invalid Binance USD-M payload") from None
        if len(self._cache) >= 32:
            self._cache.clear()
        self._cache[symbol] = (monotonic(), result)
        return result

    async def liquidations(self, symbol: str) -> AsyncIterator[bool | Liquidation]:
        """``True``/``False`` for the connection, then each forced order the venue publishes."""

        name = f"{symbol.lower()}@forceOrder"
        while True:
            try:
                async with self._connect(f"{STREAM_URL}?streams={name}") as socket:
                    yield True
                    while True:
                        # Quiet for hours is normal here, so there is no receive timeout.
                        payload = decode_frame(await socket.recv())
                        yield _liquidation(payload, name, symbol)
            except BinanceError, WebSocketException, OSError, TimeoutError:
                pass
            yield False
            await asyncio.sleep(self._delay)


def _liquidation(payload: object, name: str, symbol: str) -> Liquidation:
    try:
        assert isinstance(payload, dict) and payload["stream"] == name
        order = payload["data"]["o"]
        assert order["s"] == symbol and order["S"] in ("BUY", "SELL")
        price = PRICE.validate_python(order["ap"])
        quantity = QUANTITY.validate_python(order["z"])
        return Liquidation(_utc_ms(order["T"]), order["S"], str(price), str(quantity))
    except AssertionError, KeyError, TypeError, ValidationError:
        raise BinanceDataError("invalid Binance USD-M liquidation") from None


PRICE: TypeAdapter[Any] = TypeAdapter(PositivePrice)
QUANTITY: TypeAdapter[Any] = TypeAdapter(NonnegativeVolume)
