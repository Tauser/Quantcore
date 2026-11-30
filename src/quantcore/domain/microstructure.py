"""Versioned public trade and local order-book observations."""

from decimal import Decimal, localcontext
from itertools import pairwise
from typing import Annotated, Literal, Self

from pydantic import BaseModel, ConfigDict, Field, model_validator

from quantcore.domain.futures import Asset
from quantcore.domain.ohlcv import NonnegativeVolume, PositivePrice, UTCTimestamp

type Market = Literal["spot", "usd-m-futures"]
type TradeKind = Literal["trade", "aggregate_trade"]
type Quality = Literal[
    "qualified", "clock_unqualified", "inconsistent_order", "provisional", "unavailable"
]
SequenceID = Annotated[int, Field(ge=0, lt=2**63 - 1)]
BookPrice = Annotated[PositivePrice, Field(max_digits=64, decimal_places=32)]


class MicroContract(BaseModel):
    model_config = ConfigDict(frozen=True, strict=True, extra="forbid", hide_input_in_errors=True)


class MicroInstrument(MicroContract):
    venue: Literal["binance"] = "binance"
    market: Market
    symbol: Asset
    base_asset: Asset
    quote_asset: Asset


class Trade(MicroContract):
    kind: Literal["trade"] = "trade"
    trade_id: SequenceID
    price: PositivePrice
    quantity: PositivePrice
    quote_quantity: NonnegativeVolume | None = None
    buyer_is_maker: bool
    is_rpi: bool | None = None

    @property
    def aggressor_side(self) -> Literal["sell", "buy"]:
        return "sell" if self.buyer_is_maker else "buy"


class AggregateTrade(MicroContract):
    kind: Literal["aggregate_trade"] = "aggregate_trade"
    aggregate_trade_id: SequenceID
    first_trade_id: SequenceID
    last_trade_id: SequenceID
    price: PositivePrice
    quantity: PositivePrice
    buyer_is_maker: bool
    non_rpi_quantity: NonnegativeVolume | None = None

    @model_validator(mode="after")
    def validate_aggregation(self) -> Self:
        if self.last_trade_id < self.first_trade_id:
            raise ValueError("aggregate trade IDs are reversed")
        if self.non_rpi_quantity is not None and self.non_rpi_quantity > self.quantity:
            raise ValueError("non-RPI quantity exceeds total")
        return self

    @property
    def aggressor_side(self) -> Literal["sell", "buy"]:
        return "sell" if self.buyer_is_maker else "buy"


class PriceLevel(MicroContract):
    price: BookPrice
    quantity: NonnegativeVolume


class BookLevels(MicroContract):
    bids: tuple[PriceLevel, ...]
    asks: tuple[PriceLevel, ...]

    @model_validator(mode="after")
    def validate_unique_prices(self) -> Self:
        if any(
            len({level.price for level in side}) != len(side) for side in (self.bids, self.asks)
        ):
            raise ValueError("duplicate prices in book side")
        return self


class BookSnapshot(BookLevels):
    kind: Literal["book_snapshot"] = "book_snapshot"
    update_id: SequenceID
    depth_limit: Annotated[int, Field(ge=1, le=5000)]
    generation: Annotated[str, Field(min_length=1)]

    @model_validator(mode="after")
    def validate_snapshot(self) -> Self:
        if any(
            len(side) > self.depth_limit or any(not level.quantity for level in side)
            for side in (self.bids, self.asks)
        ):
            raise ValueError("invalid snapshot depth or quantity")
        if (
            self.bids
            and self.asks
            and max(x.price for x in self.bids) >= min(x.price for x in self.asks)
        ):
            raise ValueError("crossed snapshot")
        return self


class BookDelta(BookLevels):
    kind: Literal["book_delta"] = "book_delta"
    first_update_id: SequenceID
    last_update_id: SequenceID
    previous_update_id: SequenceID | None
    generation: Annotated[str, Field(min_length=1)]

    @model_validator(mode="after")
    def validate_sequence(self) -> Self:
        if self.first_update_id > self.last_update_id or (
            self.previous_update_id is not None and self.previous_update_id >= self.last_update_id
        ):
            raise ValueError("invalid book sequence")
        return self


class BestQuote(MicroContract):
    bid: PriceLevel
    ask: PriceLevel

    @model_validator(mode="after")
    def validate_quote(self) -> Self:
        if self.bid.price >= self.ask.price or not self.bid.quantity or not self.ask.quantity:
            raise ValueError("invalid best quote")
        return self

    @property
    def spread(self) -> Decimal:
        with localcontext() as context:
            context.prec = 65
            return self.ask.price - self.bid.price


class BookState(MicroContract):
    kind: Literal["book_state"] = "book_state"
    generation: Annotated[str, Field(min_length=1)]
    state: Literal["synchronized", "initializing", "invalid", "disconnected"]
    update_id: SequenceID | None = None
    best: BestQuote | None = None
    reason: str | None = None

    @model_validator(mode="after")
    def validate_state(self) -> Self:
        if self.state == "synchronized":
            if self.update_id is None or self.best is None or self.reason is not None:
                raise ValueError("synchronized book requires a valid sequence and quote")
        elif self.best is not None or not self.reason:
            raise ValueError("non-synchronized book requires a reason and no best quote")
        return self


class Provenance(MicroContract):
    transport: Literal["rest", "websocket", "local"]
    resource: Annotated[str, Field(min_length=1)]
    coverage: Literal["order_book_trades", "aggregate", "bounded_depth", "local_state"]
    event_at: UTCTimestamp | None = None
    published_at: UTCTimestamp | None = None
    received_at: UTCTimestamp
    processed_at: UTCTimestamp
    precommit_at: UTCTimestamp | None = None
    committed_at: UTCTimestamp | None = None
    quality: Quality

    @model_validator(mode="after")
    def validate_time(self) -> Self:
        if (self.quality == "qualified") != (self.precommit_at is not None):
            raise ValueError("qualified observations require a pre-commit timestamp")
        if self.committed_at is not None and (
            self.precommit_at is None or self.committed_at < self.precommit_at
        ):
            raise ValueError("invalid durable timestamp")
        if self.precommit_at is not None:
            times = [
                stamp
                for stamp in (
                    self.event_at,
                    self.published_at,
                    self.received_at,
                    self.processed_at,
                    self.precommit_at,
                )
                if stamp is not None
            ]
            if any(left > right for left, right in pairwise(times)):
                raise ValueError("timestamps are not in causal order")
        return self


MicroData = Annotated[
    Trade | AggregateTrade | BookSnapshot | BookDelta | BookState, Field(discriminator="kind")
]


class MicroObservation(MicroContract):
    schema_version: Literal[1] = 1
    instrument: MicroInstrument
    provenance: Provenance
    data: MicroData

    @model_validator(mode="after")
    def validate_market(self) -> Self:
        if isinstance(self.data, BookDelta) and (
            (self.data.previous_update_id is None) != (self.instrument.market == "spot")
        ):
            raise ValueError("delta predecessor must follow the market protocol")
        if isinstance(self.data, (Trade, AggregateTrade)) and self.provenance.event_at is None:
            raise ValueError("trade execution time is required")
        return self
