"""Version 1 OHLCV contract for fixed-length UTC candle windows."""

import re
from datetime import UTC, datetime, timedelta
from decimal import Decimal, InvalidOperation
from typing import Annotated, Literal, Self

from pydantic import (
    AfterValidator,
    BaseModel,
    BeforeValidator,
    ConfigDict,
    Field,
    PlainSerializer,
    PlainValidator,
    field_validator,
    model_validator,
)

_IDENTIFIER = re.compile(r"[a-z0-9][a-z0-9._-]*", re.ASCII | re.IGNORECASE)
_SYMBOL = re.compile(r"[a-z0-9][a-z0-9._-]*/[a-z0-9][a-z0-9._-]*", re.ASCII | re.IGNORECASE)
_TIMEFRAME = re.compile(r"([1-9][0-9]{0,11})([smhdw])")
_SECONDS_PER_UNIT = {"s": 1, "m": 60, "h": 3_600, "d": 86_400, "w": 604_800}
_MAX_WINDOW_SECONDS = (datetime.max - datetime.min) // timedelta(seconds=1)
_TIMESTAMP = re.compile(
    r"[0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9]{2}:[0-9]{2}:[0-9]{2}(?:\.[0-9]{1,6})?"
    r"(?:Z|[+-](?:[01][0-9]|2[0-3]):[0-5][0-9])"
)
_DECIMAL = re.compile(r"[+-]?(?:[0-9]+(?:\.[0-9]*)?|\.[0-9]+)(?:[eE][+-]?[0-9]+)?")


def _utc_timestamp(value: object) -> datetime:
    error = "timestamp must include an explicit time zone and at most six fractional digits"
    try:
        if isinstance(value, str) and _TIMESTAMP.fullmatch(value):
            value = datetime.fromisoformat(value)
        if isinstance(value, datetime) and value.utcoffset() is not None:
            return value.astimezone(UTC)
    except (ValueError, OverflowError) as exc:
        raise ValueError(error) from exc
    raise ValueError(error)


def _decimal_from_string(value: object) -> Decimal:
    if isinstance(value, str) and _DECIMAL.fullmatch(value):
        try:
            value = Decimal(value)
        except InvalidOperation as exc:
            raise ValueError("invalid decimal string") from exc
    if not isinstance(value, Decimal) or not value.is_finite():
        raise ValueError("decimal value must be a finite decimal string or Decimal")
    return value


def _positive_price(value: Decimal) -> Decimal:
    if value <= 0:
        raise ValueError("price must be positive")
    return value


def _nonnegative_volume(value: Decimal) -> Decimal:
    if value < 0:
        raise ValueError("volume must be nonnegative")
    return value


def _window_seconds(timeframe: str) -> int:
    match = _TIMEFRAME.fullmatch(timeframe)
    if match is None:
        raise ValueError("timeframe must be a positive count followed by s, m, h, d, or w")
    count, unit = match.groups()
    seconds = int(count) * _SECONDS_PER_UNIT[unit]
    if seconds > _MAX_WINDOW_SECONDS:
        raise ValueError("timeframe exceeds the supported timestamp range")
    return seconds


UTCTimestamp = Annotated[datetime, BeforeValidator(_utc_timestamp)]
ExactDecimal = Annotated[
    Decimal,
    PlainValidator(_decimal_from_string, json_schema_input_type=str),
    PlainSerializer(str, return_type=str, when_used="json"),
]
PositivePrice = Annotated[ExactDecimal, AfterValidator(_positive_price)]
NonnegativeVolume = Annotated[ExactDecimal, AfterValidator(_nonnegative_volume)]


class KlineStatistics(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True, strict=True, hide_input_in_errors=True)

    schema_version: Literal[1] = 1
    quote_volume: NonnegativeVolume
    trade_count: Annotated[int, Field(ge=0)]
    taker_buy_base_volume: NonnegativeVolume
    taker_buy_quote_volume: NonnegativeVolume

    @model_validator(mode="after")
    def validate_quote_volume(self) -> Self:
        if self.taker_buy_quote_volume > self.quote_volume:
            raise ValueError("taker buy quote volume exceeds total volume")
        return self


class CandleKey(BaseModel):
    """Identity shared across deliveries and revisions of one candle window."""

    model_config = ConfigDict(extra="forbid", frozen=True, strict=True)

    venue: str
    market: str
    symbol: str
    timeframe: str
    open_time: UTCTimestamp

    @field_validator("venue", "market")
    @classmethod
    def normalize_identifier(cls, value: str) -> str:
        identifier = value.strip()
        if not _IDENTIFIER.fullmatch(identifier):
            raise ValueError("venue and market must be nonempty ASCII identifiers")
        return identifier.lower()

    @field_validator("symbol")
    @classmethod
    def normalize_symbol(cls, value: str) -> str:
        symbol = value.strip()
        if not _SYMBOL.fullmatch(symbol):
            raise ValueError("symbol must use BASE/QUOTE notation with ASCII asset identifiers")
        return symbol.upper()

    @field_validator("timeframe")
    @classmethod
    def normalize_timeframe(cls, value: str) -> str:
        seconds = _window_seconds(value)
        for unit in ("w", "d", "h", "m"):
            count, remainder = divmod(seconds, _SECONDS_PER_UNIT[unit])
            if remainder == 0:
                return f"{count}{unit}"
        return f"{seconds}s"


class CandleProvenance(BaseModel):
    """Source identifiers and the time this delivery was collected."""

    model_config = ConfigDict(extra="forbid", frozen=True, strict=True)

    source_symbol: str
    resource: str
    transport: Literal["rest", "websocket"]
    collected_at: UTCTimestamp

    @field_validator("source_symbol", "resource")
    @classmethod
    def validate_source_reference(cls, value: str) -> str:
        if not value.strip():
            raise ValueError("source symbol and resource must be nonempty")
        return value


class _OHLCV(BaseModel):
    """OHLCV observation over the half-open window [open_time, end_time)."""

    model_config = ConfigDict(extra="forbid", frozen=True, strict=True)

    key: CandleKey
    end_time: UTCTimestamp
    open: PositivePrice
    high: PositivePrice
    low: PositivePrice
    close: PositivePrice
    volume: NonnegativeVolume
    is_final: bool
    provenance: CandleProvenance
    statistics: KlineStatistics | None = None

    @model_validator(mode="after")
    def validate_observation(self) -> Self:
        duration = timedelta(seconds=_window_seconds(self.key.timeframe))
        if self.end_time - self.key.open_time != duration:
            raise ValueError("candle window duration must match its timeframe")
        if self.low > min(self.open, self.close) or self.high < max(self.open, self.close):
            raise ValueError("open and close prices must be within the low and high prices")
        if self.statistics is not None and self.statistics.taker_buy_base_volume > self.volume:
            raise ValueError("taker buy base volume exceeds total volume")
        return self

    def _validate_collection_time(self) -> None:
        if self.provenance.collected_at < self.key.open_time:
            raise ValueError("candle must be collected at or after its open time")
        if self.is_final and self.provenance.collected_at < self.end_time:
            raise ValueError("final candle must be collected at or after its end time")


class OHLCVCandle(_OHLCV):
    schema_version: Literal["1"] = "1"

    @model_validator(mode="after")
    def validate_clock(self) -> Self:
        self._validate_collection_time()
        return self


class _TimedOHLCV(_OHLCV):
    """OHLCV with independent exchange, receipt and processing clocks."""

    event_at: UTCTimestamp | None
    available_at: UTCTimestamp

    @model_validator(mode="after")
    def validate_clock(self) -> Self:
        if self.provenance.transport == "rest":
            if self.event_at is not None:
                raise ValueError("REST klines do not include an event timestamp")
            self._validate_collection_time()
            return self
        if self.event_at is None or self.event_at < self.key.open_time:
            raise ValueError("WebSocket event must have an exchange time at or after open")
        if self.is_final and self.event_at < self.end_time - timedelta(milliseconds=1):
            raise ValueError("final WebSocket event precedes the exchange close")
        return self


class OHLCVCandleV2(_TimedOHLCV):
    schema_version: Literal["2"] = "2"


class OHLCVCandleV3(_TimedOHLCV):
    schema_version: Literal["3"] = "3"
    clock_qualified: bool = False


type TimedCandle = OHLCVCandleV2 | OHLCVCandleV3
type CandleObservation = OHLCVCandle | TimedCandle
type CandleSeries = tuple[str, str, str, str]
