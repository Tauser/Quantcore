"""Binance Spot WebSocket kline subscription and payload normalization."""

import json
import re
from collections.abc import Mapping
from dataclasses import dataclass
from datetime import datetime
from typing import Annotated, Literal

from pydantic import BaseModel, BeforeValidator, ConfigDict, Field, ValidationError

from quantcore.domain.ohlcv import CandleSeries, NonnegativeVolume, OHLCVCandleV3, PositivePrice
from quantcore.market_data.binance import BinanceDataError, SpotInterval, SpotSymbol, _utc_ms

STREAM_URL = "wss://data-stream.binance.vision/stream"
MAX_STREAMS = 1024


@dataclass(frozen=True)
class KlineStream:
    symbol: SpotSymbol
    interval: SpotInterval

    def __post_init__(self) -> None:
        if not re.fullmatch(r"[A-Z0-9._-]+", self.symbol.source_symbol):
            raise ValueError("Binance symbol is incompatible with kline subscriptions")
        if self.symbol.canonical_symbol is None or not self.symbol.spot_allowed:
            raise ValueError("invalid Binance Spot mapping for WebSocket subscription")

    @property
    def name(self) -> str:
        return f"{self.symbol.source_symbol.lower()}@kline_{self.interval.name}"

    @property
    def series(self) -> CandleSeries:
        canonical = self.symbol.canonical_symbol
        assert canonical is not None
        return "binance", "spot", canonical, self.interval.name


def _wire_string(value: object) -> str:
    if not isinstance(value, str):
        raise ValueError("Binance decimal fields must be strings")
    return value


_WirePrice = Annotated[PositivePrice, BeforeValidator(_wire_string)]
_WireVolume = Annotated[NonnegativeVolume, BeforeValidator(_wire_string)]


class _Kline(BaseModel):
    model_config = ConfigDict(strict=True)
    opening_ms: int = Field(alias="t")
    closing_ms: int = Field(alias="T")
    symbol: str = Field(alias="s")
    interval: str = Field(alias="i")
    first_trade: int = Field(alias="f")
    last_trade: int = Field(alias="L")
    open: _WirePrice = Field(alias="o")
    close: _WirePrice = Field(alias="c")
    high: _WirePrice = Field(alias="h")
    low: _WirePrice = Field(alias="l")
    volume: _WireVolume = Field(alias="v")
    trades: int = Field(alias="n", ge=0)
    final: bool = Field(alias="x")
    quote_volume: _WireVolume = Field(alias="q")
    taker_base_volume: _WireVolume = Field(alias="V")
    taker_quote_volume: _WireVolume = Field(alias="Q")


class _KlineEvent(BaseModel):
    model_config = ConfigDict(strict=True)
    e: Literal["kline"]
    E: int
    s: str
    k: _Kline


class _Shutdown(BaseModel):
    model_config = ConfigDict(strict=True)
    e: Literal["serverShutdown"]
    E: int
    T: int | None = None


class _Combined(BaseModel):
    model_config = ConfigDict(strict=True)
    stream: str
    data: _KlineEvent | _Shutdown


def _unique_members(pairs: list[tuple[str, object]]) -> dict[str, object]:
    result = dict(pairs)
    if len(result) != len(pairs):
        raise ValueError("duplicate JSON member")
    return result


def _invalid_constant(_: str) -> object:
    raise ValueError("invalid JSON constant")


def decode_frame(message: str | bytes) -> object:
    try:
        return json.loads(
            message, object_pairs_hook=_unique_members, parse_constant=_invalid_constant
        )
    except ValueError, RecursionError:
        raise BinanceDataError("invalid Binance WebSocket JSON") from None


@dataclass(frozen=True)
class ReceivedKline:
    stream: KlineStream
    received_at: datetime
    event_at: datetime
    opening: datetime
    end: datetime
    kline: _Kline
    clock_generation: int = 0
    received_tick: float = 0
    clock_qualified: bool = False

    def observation(self, available_at: datetime) -> OHLCVCandleV3:
        venue, market, symbol, timeframe = self.stream.series
        return OHLCVCandleV3.model_validate(
            {
                "key": {
                    "venue": venue,
                    "market": market,
                    "symbol": symbol,
                    "timeframe": timeframe,
                    "open_time": self.opening,
                },
                "end_time": self.end,
                "open": self.kline.open,
                "high": self.kline.high,
                "low": self.kline.low,
                "close": self.kline.close,
                "volume": self.kline.volume,
                "statistics": {
                    "quote_volume": self.kline.quote_volume,
                    "trade_count": self.kline.trades,
                    "taker_buy_base_volume": self.kline.taker_base_volume,
                    "taker_buy_quote_volume": self.kline.taker_quote_volume,
                },
                "is_final": self.kline.final,
                "provenance": {
                    "source_symbol": self.kline.symbol,
                    "resource": self.stream.name,
                    "transport": "websocket",
                    "collected_at": self.received_at,
                },
                "event_at": self.event_at,
                "available_at": available_at,
                "clock_qualified": self.clock_qualified,
            }
        )


def normalize_message(
    payload: object, streams: Mapping[str, KlineStream], received_at: datetime
) -> ReceivedKline | None:
    """Parse a combined frame. A validated server shutdown notice returns None."""
    try:
        frame = _Combined.model_validate(payload)
        event = frame.data
        event_at = _utc_ms(event.E)
        if isinstance(event, _Shutdown):
            if frame.stream != "!serverShutdown" or (
                event.T is not None and _utc_ms(event.T) < event_at
            ):
                raise BinanceDataError("invalid Binance WebSocket shutdown notice")
            return None
        stream = streams.get(frame.stream)
        kline = event.k
        if (
            stream is None
            or event.s != stream.symbol.source_symbol
            or kline.symbol != event.s
            or kline.interval != stream.interval.name
            or stream.interval.floor(kline.opening_ms) != kline.opening_ms
            or kline.opening_ms + stream.interval.duration_ms - 1 != kline.closing_ms
            or (kline.closing_ms if kline.final else kline.opening_ms) > event.E
            or (kline.trades > 0 and not 0 <= kline.first_trade <= kline.last_trade)
        ):
            raise BinanceDataError("invalid Binance WebSocket kline identity or chronology")
        if (
            kline.taker_base_volume > kline.volume
            or kline.taker_quote_volume > kline.quote_volume
            or kline.low > min(kline.open, kline.close)
            or kline.high < max(kline.open, kline.close)
        ):
            raise BinanceDataError("invalid Binance WebSocket kline prices or volumes")
        receipt = ReceivedKline(
            stream,
            received_at,
            event_at,
            _utc_ms(kline.opening_ms),
            _utc_ms(kline.closing_ms + 1),
            kline,
        )
        return receipt
    except ValidationError:
        raise BinanceDataError("invalid Binance WebSocket payload") from None
