"""Version 1 public Binance USD-M perpetual market-data contracts."""

from datetime import datetime, timedelta
from itertools import pairwise
from typing import Annotated, Literal, Self

from pydantic import BaseModel, ConfigDict, Field, model_validator

from quantcore.domain.ohlcv import (
    ExactDecimal,
    KlineStatistics,
    NonnegativeVolume,
    PositivePrice,
    UTCTimestamp,
)

Asset = Annotated[str, Field(pattern=r"^[\p{L}\p{N}_-]+$")]
CandleInterval = Literal[
    "1m",
    "3m",
    "5m",
    "15m",
    "30m",
    "1h",
    "2h",
    "4h",
    "6h",
    "8h",
    "12h",
    "1d",
    "3d",
    "1w",
    "1M",
]
MetricPeriod = Literal["5m", "15m", "30m", "1h", "2h", "4h", "6h", "12h", "1d"]
Fraction = Annotated[NonnegativeVolume, Field(le=1)]


class FuturesContract(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True, strict=True, hide_input_in_errors=True)


class PerpetualInstrument(FuturesContract):
    schema_version: Literal[1] = 1
    venue: Literal["binance"] = "binance"
    market: Literal["usd-m-futures"] = "usd-m-futures"
    contract_type: Literal["PERPETUAL", "TRADIFI_PERPETUAL"] = "PERPETUAL"
    symbol: Asset
    base_asset: Asset
    quote_asset: Asset
    margin_asset: Asset


class InstrumentStatus(FuturesContract):
    kind: Literal["instrument"] = "instrument"
    status: Annotated[str, Field(min_length=1)]
    onboard_at: UTCTimestamp | None = None


def candle_end(start: datetime, interval: CandleInterval) -> datetime:
    if interval == "1M":
        return (start.replace(day=28) + timedelta(days=4)).replace(day=1)
    unit_seconds = {"m": 60, "h": 3600, "d": 86400, "w": 604800}
    return start + timedelta(seconds=int(interval[:-1]) * unit_seconds[interval[-1]])


class FuturesCandle(FuturesContract):
    kind: Literal["ohlcv"] = "ohlcv"
    schema_version: Literal[1, 2] = 1
    interval: CandleInterval
    open_at: UTCTimestamp
    end_at: UTCTimestamp
    open: PositivePrice
    high: PositivePrice
    low: PositivePrice
    close: PositivePrice
    base_volume: NonnegativeVolume
    quote_volume: NonnegativeVolume
    final: bool
    statistics: KlineStatistics | None = None

    @model_validator(mode="after")
    def validate_bar(self) -> Self:
        if self.statistics is not None and (
            self.schema_version != 2
            or self.statistics.quote_volume != self.quote_volume
            or self.statistics.taker_buy_base_volume > self.base_volume
        ):
            raise ValueError("invalid USD-M candle statistics")
        if not self.low <= min(self.open, self.close) <= max(self.open, self.close) <= self.high:
            raise ValueError("invalid OHLC bounds")
        if self.end_at != candle_end(self.open_at, self.interval):
            raise ValueError("invalid candle duration")
        if self.interval == "1M" and (
            self.open_at.day != 1
            or self.open_at != self.open_at.replace(hour=0, minute=0, second=0, microsecond=0)
        ):
            raise ValueError("monthly candle must open at midnight UTC on the first day")
        return self


class OpenInterest(FuturesContract):
    kind: Literal["open_interest"] = "open_interest"
    period: MetricPeriod | None = None
    base_quantity: NonnegativeVolume
    quote_notional: NonnegativeVolume | None = None

    @model_validator(mode="after")
    def validate_scope(self) -> Self:
        if self.period is None and self.quote_notional is not None:
            raise ValueError("snapshot open interest does not publish quote notional")
        return self


class FundingRate(FuturesContract):
    kind: Literal["funding"] = "funding"
    state: Literal["announced", "applied"]
    effective_at: UTCTimestamp
    rate: ExactDecimal
    rate_type: Literal["Regular", "Special"] | None = None
    charge_mark_price: PositivePrice | None = None

    @model_validator(mode="after")
    def validate_announcement(self) -> Self:
        if self.state == "announced" and (
            self.rate_type is not None or self.charge_mark_price is not None
        ):
            raise ValueError("announced funding cannot contain settlement attributes")
        return self


class MarkPrice(FuturesContract):
    kind: Literal["mark_price"] = "mark_price"
    price: PositivePrice


class IndexPrice(FuturesContract):
    kind: Literal["index_price"] = "index_price"
    price: PositivePrice


class LongShortRatio(FuturesContract):
    kind: Literal["long_short"] = "long_short"
    population: Literal["global_accounts", "top_accounts", "top_positions"]
    period: MetricPeriod
    ratio: NonnegativeVolume
    long_fraction: Fraction
    short_fraction: Fraction


class Liquidation(FuturesContract):
    kind: Literal["liquidation"] = "liquidation"
    order_side: Literal["BUY", "SELL"]
    order_type: Annotated[str, Field(min_length=1)]
    time_in_force: Annotated[str, Field(min_length=1)]
    order_status: Annotated[str, Field(min_length=1)]
    base_quantity: PositivePrice
    order_price: NonnegativeVolume
    average_price: NonnegativeVolume
    last_filled_base: NonnegativeVolume
    filled_base: NonnegativeVolume

    @model_validator(mode="after")
    def validate_fill(self) -> Self:
        if not self.last_filled_base <= self.filled_base <= self.base_quantity:
            raise ValueError("invalid liquidation fill quantities")
        return self


FuturesData = Annotated[
    InstrumentStatus
    | FuturesCandle
    | OpenInterest
    | FundingRate
    | MarkPrice
    | IndexPrice
    | LongShortRatio
    | Liquidation,
    Field(discriminator="kind"),
]


class FuturesObservation(FuturesContract):
    schema_version: Literal[1] = 1
    instrument: PerpetualInstrument
    transport: Literal["rest", "websocket"]
    resource: Annotated[str, Field(min_length=1)]
    event_at: UTCTimestamp | None
    published_at: UTCTimestamp | None
    collected_at: UTCTimestamp
    processed_at: UTCTimestamp
    temporal_status: Literal["qualified", "clock_unqualified", "inconsistent_order", "provisional"]
    available_at: UTCTimestamp | None
    committed_at: UTCTimestamp | None = None
    data: FuturesData

    @model_validator(mode="after")
    def validate_timing(self) -> Self:
        if (self.event_at is None) != isinstance(self.data, InstrumentStatus):
            raise ValueError("only catalog observations may omit event time")
        if self.transport == "websocket" and self.published_at is None:
            raise ValueError("WebSocket observation requires source dispatch time")
        if isinstance(self.data, FuturesCandle):
            boundary = self.data.end_at if self.data.final else self.data.open_at
            if self.event_at != boundary:
                raise ValueError("candle event time must identify the applicable window boundary")
        if isinstance(self.data, FundingRate):
            if self.data.state == "applied" and (
                self.transport != "rest" or self.event_at != self.data.effective_at
            ):
                raise ValueError("applied funding requires the REST settlement timestamp")
            if self.data.state == "announced" and self.transport != "websocket":
                raise ValueError("announced funding requires a public stream announcement")
        if isinstance(self.data, Liquidation) and self.transport != "websocket":
            raise ValueError("observed liquidation requires public WebSocket provenance")
        if self.temporal_status == "qualified":
            if (
                self.available_at is None
                or self.available_at < self.processed_at
                or not self.chronological
            ):
                raise ValueError("qualified availability requires causal timestamps")
            if isinstance(self.data, FuturesCandle) and not self.data.final:
                raise ValueError("partial candle cannot have qualified availability")
        elif self.available_at is not None:
            raise ValueError("unqualified observations have no confirmatory availability")
        if self.committed_at is not None and (
            self.available_at is None or self.committed_at < self.available_at
        ):
            raise ValueError("durable availability must follow pre-commit availability")
        return self

    @property
    def chronological(self) -> bool:
        times = [self.collected_at, self.processed_at]
        if self.published_at is not None:
            times.insert(0, self.published_at)
        if self.event_at is not None:
            times.insert(0, self.event_at)
        return all(left <= right for left, right in pairwise(times))
