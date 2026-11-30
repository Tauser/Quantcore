"""Read-only asynchronous adapter for Binance Spot public REST."""

from asyncio import sleep
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from logging import Logger
from threading import Lock
from time import monotonic
from typing import Self

import httpx
from pydantic import (
    BaseModel,
    ConfigDict,
    Field,
    StrictInt,
    StrictStr,
    TypeAdapter,
    ValidationError,
    field_validator,
)

from quantcore.domain.ohlcv import CandleKey, OHLCVCandleV3
from quantcore.settings import BinanceSettings

BASE_URL = "https://data-api.binance.vision"
KLINES = "/api/v3/klines"
EXCHANGE_INFO = "/api/v3/exchangeInfo"
SERVER_TIME = "/api/v3/time"
EPOCH = datetime(1970, 1, 1, tzinfo=UTC)
MILLISECOND = timedelta(milliseconds=1)
DAY_MS = 86_400_000
_WEIGHTS = {EXCHANGE_INFO: 20, KLINES: 2, SERVER_TIME: 1}
_RETRY_STATUS = {408, 429}


class BinanceError(Exception):
    """Base class for sanitized Binance failures."""


class BinanceRequestError(BinanceError):
    def __init__(self, resource: str, status: int | None = None) -> None:
        self.status = status
        reason = f"HTTP {status}" if status is not None else "transport failure"
        super().__init__(f"Binance {resource}: {reason}")


class BinanceDataError(BinanceError):
    """The response violates the supported source or domain contract."""


class RestRateLimiter:
    """Share request weight and exchange cooldown across public REST clients."""

    def __init__(self) -> None:
        self._lock = Lock()
        self._next_request = 0.0
        self._cooldown_until = 0.0
        self._cooldown_status = 429

    async def acquire(self, resource: str, spacing: float, max_wait: float) -> None:
        while True:
            with self._lock:
                now = monotonic()
                delay = max(self._next_request, self._cooldown_until) - now
                if self._cooldown_until - now > max_wait:
                    raise BinanceRequestError(resource, self._cooldown_status)
                if delay <= 0:
                    self._next_request = now + spacing
                    return
            await sleep(delay)

    def defer(self, seconds: float, *, status: int | None = None) -> None:
        with self._lock:
            until = monotonic() + seconds
            if status is None:
                self._next_request = max(self._next_request, until)
            elif until > self._cooldown_until:
                self._cooldown_until = until
                self._cooldown_status = status


_REST_LIMITER = RestRateLimiter()


class SpotSymbol(BaseModel):
    model_config = ConfigDict(frozen=True, strict=True, hide_input_in_errors=True)

    source_symbol: str = Field(alias="symbol", min_length=1)
    base_asset: str = Field(alias="baseAsset", min_length=1)
    quote_asset: str = Field(alias="quoteAsset", min_length=1)
    status: str = Field(min_length=1)
    spot_allowed: bool = Field(alias="isSpotTradingAllowed")

    @field_validator("source_symbol", "base_asset", "quote_asset", "status")
    @classmethod
    def validate_identifier(cls, value: str) -> str:
        if not value.isprintable() or any(char.isspace() for char in value):
            raise ValueError("invalid Binance symbol metadata identifier")
        return value

    @property
    def canonical_symbol(self) -> str | None:
        try:
            return CandleKey.normalize_symbol(f"{self.base_asset}/{self.quote_asset}")
        except ValueError:
            return None


class _ExchangeInfo(BaseModel):
    model_config = ConfigDict(strict=True, hide_input_in_errors=True)
    symbols: list[SpotSymbol]


# The unused fields are validated for shape and type. The final slot is ignored.
type _Kline = tuple[
    StrictInt,
    StrictStr,
    StrictStr,
    StrictStr,
    StrictStr,
    StrictStr,
    StrictInt,
    StrictStr,
    StrictInt,
    StrictStr,
    StrictStr,
    object,
]
_KLINES_PAYLOAD: TypeAdapter[list[_Kline]] = TypeAdapter(list[_Kline])


@dataclass(frozen=True)
class SpotInterval:
    name: str
    duration_ms: int
    offset_ms: int = 0

    @classmethod
    def parse(cls, value: str) -> Self:
        name = CandleKey.normalize_timeframe(value)
        if name not in _FIXED_INTERVALS:
            raise ValueError("unsupported fixed Binance Spot interval")
        duration, offset = _FIXED_INTERVALS[name]
        return cls(name, duration, offset)

    def floor(self, timestamp_ms: int) -> int:
        return timestamp_ms - (timestamp_ms - self.offset_ms) % self.duration_ms

    def ceil(self, timestamp_ms: int) -> int:
        return self.floor(timestamp_ms + self.duration_ms - 1)


_FIXED_INTERVALS = {
    "1s": (1_000, 0),
    **{f"{n}m": (n * 60_000, 0) for n in (1, 3, 5, 15, 30)},
    **{f"{n}h": (n * 3_600_000, 0) for n in (1, 2, 4, 6, 8, 12)},
    "1d": (DAY_MS, 0),
    "3d": (3 * DAY_MS, DAY_MS),
    "1w": (7 * DAY_MS, 4 * DAY_MS),
}


@dataclass(frozen=True)
class KlinePage:
    candles: tuple[OHLCVCandleV3, ...]
    duplicates: int


@dataclass(frozen=True)
class ServerClockReading:
    exchange_at: datetime
    received_at: datetime
    request_rtt_ms: float


def _utc_ms(value: object) -> datetime:
    if not isinstance(value, int) or isinstance(value, bool) or value < 0:
        raise BinanceDataError("invalid Binance millisecond timestamp")
    try:
        return EPOCH + timedelta(milliseconds=value)
    except OverflowError:
        raise BinanceDataError("Binance millisecond timestamp out of range") from None


def _retry_after(response: httpx.Response) -> int | None:
    raw = response.headers.get("Retry-After", "").strip()
    if raw.isascii() and raw.isdecimal() and len(raw) <= 12:
        return int(raw)
    return None


class BinancePublicRest:
    def __init__(
        self,
        settings: BinanceSettings,
        logger: Logger,
        *,
        base_url: str,
        limiter: RestRateLimiter,
        transport: httpx.AsyncBaseTransport | None = None,
    ) -> None:
        self._settings = settings
        self._logger = logger
        self._http = httpx.AsyncClient(
            base_url=base_url, timeout=settings.timeout_seconds, transport=transport
        )
        self._limiter = limiter

    async def __aenter__(self) -> Self:
        return self

    async def __aexit__(self, *_exc: object) -> None:
        await self._http.aclose()

    async def _request(
        self,
        resource: str,
        params: dict[str, str | int] | None = None,
        *,
        spacing: float,
        quota: tuple[RestRateLimiter, float] | None = None,
    ) -> tuple[object, datetime, float]:
        for attempt in range(self._settings.max_retries + 1):
            if quota is not None:
                await quota[0].acquire(resource, quota[1], self._settings.max_backoff_seconds)
            await self._limiter.acquire(
                resource,
                spacing,
                self._settings.max_backoff_seconds,
            )
            status: int | None = None
            retry_after: int | None = None
            try:
                started = monotonic()
                response = await self._http.get(resource, params=params)
            except httpx.TransportError:
                pass
            else:
                status = response.status_code
                if status == 200:
                    collected_at = datetime.now(UTC)
                    request_rtt_ms = (monotonic() - started) * 1_000
                    try:
                        return response.json(), collected_at, request_rtt_ms
                    except ValueError, RecursionError:
                        raise BinanceDataError(f"invalid JSON from Binance {resource}") from None
                retry_after = _retry_after(response)

            backoff = min(
                self._settings.max_backoff_seconds,
                self._settings.initial_backoff_seconds * 2**attempt,
            )
            retryable = status is None or status in _RETRY_STATUS or 500 <= status < 600
            if status is not None and (
                status in (418, 429) or (retryable and retry_after is not None)
            ):
                pause = max(backoff, retry_after or (120 if status == 418 else 0))
                self._limiter.defer(pause, status=status)

            fields = {"resource": resource, "status": status, "attempt": attempt + 1}
            if (
                not retryable
                or attempt == self._settings.max_retries
                or (retry_after is not None and retry_after > self._settings.max_backoff_seconds)
            ):
                self._logger.warning("binance_request_failed", extra={"fields": fields})
                raise BinanceRequestError(resource, status)
            self._logger.warning("binance_request_retry", extra={"fields": fields})
            self._limiter.defer(max(backoff, retry_after or 0))
        raise AssertionError("request attempts must be positive")


class BinanceSpotClient(BinancePublicRest):
    def __init__(
        self,
        settings: BinanceSettings,
        logger: Logger,
        *,
        transport: httpx.AsyncBaseTransport | None = None,
        limiter: RestRateLimiter | None = None,
    ) -> None:
        super().__init__(
            settings,
            logger,
            base_url=BASE_URL,
            transport=transport,
            limiter=limiter or (_REST_LIMITER if transport is None else RestRateLimiter()),
        )

    async def _get(
        self, resource: str, params: dict[str, str | int] | None = None
    ) -> tuple[object, datetime, float]:
        return await self._request(
            resource, params, spacing=_WEIGHTS[resource] * 60 / self._settings.weight_per_minute
        )

    async def _symbols(self, source_symbol: str | None) -> list[SpotSymbol]:
        params: dict[str, str | int] = {"showPermissionSets": "false"}
        if source_symbol is None:
            params["permissions"] = "SPOT"
        else:
            params["symbol"] = source_symbol
        payload, _, _ = await self._get(EXCHANGE_INFO, params)
        try:
            symbols = _ExchangeInfo.model_validate(payload).symbols
        except ValidationError:
            raise BinanceDataError("invalid Binance exchangeInfo payload") from None
        if len({symbol.source_symbol for symbol in symbols}) != len(symbols):
            raise BinanceDataError("duplicate symbol in Binance exchangeInfo")
        return symbols

    async def list_symbols(self) -> tuple[SpotSymbol, ...]:
        return tuple(
            sorted(
                (
                    symbol
                    for symbol in await self._symbols(None)
                    if symbol.status == "TRADING" and symbol.spot_allowed
                ),
                key=lambda symbol: symbol.source_symbol,
            )
        )

    async def resolve_symbol(self, value: str) -> SpotSymbol:
        value = value.strip().upper()
        canonical = CandleKey.normalize_symbol(value) if "/" in value else None
        source_symbol = value.replace("/", "")
        if not source_symbol or any(char.isspace() for char in source_symbol):
            raise ValueError("invalid Binance Spot symbol")
        symbols = await self._symbols(source_symbol)
        if len(symbols) != 1 or symbols[0].source_symbol != source_symbol:
            raise BinanceDataError("Binance did not return the requested symbol")
        symbol = symbols[0]
        if (
            not symbol.spot_allowed
            or symbol.canonical_symbol is None
            or (canonical is not None and symbol.canonical_symbol != canonical)
        ):
            raise BinanceDataError("requested symbol lacks a compatible Binance Spot mapping")
        return symbol

    async def server_time(self) -> datetime:
        exchange_time, _ = await self.server_clock()
        return exchange_time

    async def server_clock(self) -> tuple[datetime, datetime]:
        reading = await self.server_clock_reading()
        return reading.exchange_at, reading.received_at

    async def server_clock_reading(self) -> ServerClockReading:
        payload, received_at, rtt_ms = await self._get(SERVER_TIME)
        if not isinstance(payload, dict):
            raise BinanceDataError("invalid Binance time payload")
        return ServerClockReading(_utc_ms(payload.get("serverTime")), received_at, rtt_ms)

    async def kline_page(
        self,
        symbol: SpotSymbol,
        interval: SpotInterval,
        *,
        start_ms: int,
        stop_ms: int,
        limit: int,
        as_of: datetime,
    ) -> KlinePage:
        canonical = symbol.canonical_symbol
        if canonical is None or not symbol.spot_allowed:
            raise ValueError("symbol must have a compatible Binance Spot mapping")
        if type(limit) is not int or not 1 <= limit <= 1000 or not 0 <= start_ms < stop_ms:
            raise ValueError("invalid Binance kline page bounds")
        payload, collected_at, _ = await self._get(
            KLINES,
            {
                "symbol": symbol.source_symbol,
                "interval": interval.name,
                "startTime": start_ms,
                "endTime": stop_ms - 1,
                "limit": limit,
                "timeZone": "0",
            },
        )
        try:
            rows = _KLINES_PAYLOAD.validate_python(payload)
        except ValidationError:
            raise BinanceDataError("invalid Binance kline payload") from None
        if len(rows) > limit:
            raise BinanceDataError("Binance kline page exceeds requested limit")

        by_open: dict[int, OHLCVCandleV3] = {}
        for opening, op, high, low, close, volume, closing, quote, trades, tb, tq, _ in rows:
            if not start_ms <= opening < stop_ms or interval.floor(opening) != opening:
                raise BinanceDataError("Binance kline outside requested bounds or UTC grid")
            if closing + 1 != opening + interval.duration_ms:
                raise BinanceDataError("Binance kline close time does not match its interval")
            end = _utc_ms(closing + 1)
            try:
                candle = OHLCVCandleV3.model_validate(
                    {
                        "key": {
                            "venue": "binance",
                            "market": "spot",
                            "symbol": canonical,
                            "timeframe": interval.name,
                            "open_time": _utc_ms(opening),
                        },
                        "end_time": end,
                        "open": op,
                        "high": high,
                        "low": low,
                        "close": close,
                        "volume": volume,
                        "event_at": None,
                        "available_at": collected_at,
                        "statistics": {
                            "quote_volume": quote,
                            "trade_count": trades,
                            "taker_buy_base_volume": tb,
                            "taker_buy_quote_volume": tq,
                        },
                        "is_final": end <= min(as_of, collected_at),
                        "provenance": {
                            "source_symbol": symbol.source_symbol,
                            "resource": KLINES,
                            "transport": "rest",
                            "collected_at": collected_at,
                        },
                    }
                )
            except ValidationError:
                raise BinanceDataError("Binance kline violates the OHLCV contract") from None
            existing = by_open.get(opening)
            if existing is not None and existing != candle:
                raise BinanceDataError("conflicting duplicate in Binance kline page")
            by_open[opening] = candle
        return KlinePage(
            tuple(by_open[key] for key in sorted(by_open)),
            duplicates=len(rows) - len(by_open),
        )
