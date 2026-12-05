"""Public Spot and USD-M trade/depth wire normalization."""

from dataclasses import dataclass
from datetime import datetime
from itertools import pairwise
from typing import Literal

from pydantic import ValidationError

from quantcore.domain.microstructure import (
    AggregateTrade,
    BookDelta,
    BookSnapshot,
    BookState,
    MicroData,
    MicroInstrument,
    MicroObservation,
    PriceLevel,
    Provenance,
    Quality,
    Trade,
    TradeKind,
)
from quantcore.market_data.binance import BinanceDataError, BinanceSpotClient, _utc_ms
from quantcore.market_data.binance_futures import BinanceFuturesClient
from quantcore.market_data.clock import ClockMonitor
from quantcore.market_data.futures_normalize import wire_object, wire_rows
from quantcore.market_data.websocket import decode_frame

type Feed = Literal["trade", "aggTrade", "depth@100ms"]


@dataclass(frozen=True)
class MicroReceipt:
    received_at: datetime
    generation: int | None


def observe(
    instrument: MicroInstrument,
    data: MicroData,
    clock: ClockMonitor,
    receipt: MicroReceipt,
    *,
    transport: Literal["rest", "websocket", "local"],
    resource: str,
    event: datetime | None = None,
    published: datetime | None = None,
) -> MicroObservation:
    processed, tick = clock.read()
    stamps = [stamp for stamp in (event, published, receipt.received_at, processed) if stamp]
    quality: Quality
    if any(left > right for left, right in pairwise(stamps)):
        quality = "inconsistent_order"
    elif isinstance(data, BookState) and data.state != "synchronized":
        quality = "unavailable"
    elif receipt.generation != clock.generation or clock.status(tick).health != "healthy":
        quality = "clock_unqualified"
    else:
        quality = "qualified"
    coverage: Literal["order_book_trades", "aggregate", "bounded_depth", "local_state"]
    if isinstance(data, Trade):
        coverage = "order_book_trades"
    elif isinstance(data, AggregateTrade):
        coverage = "aggregate"
    elif isinstance(data, BookState):
        coverage = "local_state"
    else:
        coverage = "bounded_depth"
    return MicroObservation(
        instrument=instrument,
        data=data,
        provenance=Provenance(
            transport=transport,
            resource=resource,
            coverage=coverage,
            event_at=event,
            published_at=published,
            received_at=receipt.received_at,
            processed_at=processed,
            precommit_at=processed if quality == "qualified" else None,
            quality=quality,
        ),
    )


def _trade(row: dict[str, object], *, aggregate: bool, stream: bool) -> Trade | AggregateTrade:
    if aggregate:
        return AggregateTrade.model_validate(
            {
                "aggregate_trade_id": row["a"],
                "first_trade_id": row["f"],
                "last_trade_id": row["l"],
                "price": row["p"],
                "quantity": row["q"],
                "buyer_is_maker": row["m"],
                "non_rpi_quantity": row.get("nq"),
            }
        )
    return Trade.model_validate(
        {
            "trade_id": row["t" if stream else "id"],
            "price": row["p" if stream else "price"],
            "quantity": row["q" if stream else "qty"],
            "buyer_is_maker": row["m" if stream else "isBuyerMaker"],
            "quote_quantity": row.get("quoteQty"),
            "is_rpi": row.get("isRPITrade"),
        }
    )


def _levels(value: object, *, limit: int) -> tuple[PriceLevel, ...]:
    rows = wire_rows(value)
    if len(rows) > limit:
        raise BinanceDataError("oversized Binance depth payload")
    levels = []
    for raw in rows:
        fields = wire_rows(raw)
        if len(fields) != 2:
            raise BinanceDataError("invalid Binance depth level")
        levels.append(PriceLevel.model_validate({"price": fields[0], "quantity": fields[1]}))
    return tuple(levels)


def stream_observation(
    frame: str | bytes,
    instrument: MicroInstrument,
    feed: Feed,
    generation: str,
    receipt: MicroReceipt,
    clock: ClockMonitor,
) -> MicroObservation:
    try:
        row = wire_object(decode_frame(frame))
        if row.get("e") == "serverShutdown":
            raise BinanceDataError("Binance announced websocket shutdown")
        event_type = "depthUpdate" if feed == "depth@100ms" else feed
        futures = instrument.market == "usd-m-futures"
        wire_market = row.get("st", 1)
        if (
            row.get("s") != instrument.symbol
            or row.get("e") != event_type
            or (futures and (type(wire_market) is not int or wire_market != 1))
            or (futures and feed == "trade")
        ):
            raise BinanceDataError("unexpected Binance microstructure stream identity")
        published = _utc_ms(row["E"])
        if feed == "depth@100ms":
            data: MicroData = BookDelta.model_validate(
                {
                    "generation": generation,
                    "first_update_id": row["U"],
                    "last_update_id": row["u"],
                    "previous_update_id": row["pu"] if futures else None,
                    "bids": _levels(row["b"], limit=7500),
                    "asks": _levels(row["a"], limit=7500),
                }
            )
            event = _utc_ms(row["T"]) if futures else None
        else:
            data = _trade(row, aggregate=feed == "aggTrade", stream=True)
            event = _utc_ms(row["T"])
        return observe(
            instrument,
            data,
            clock,
            receipt,
            transport="websocket",
            resource=f"{instrument.symbol.lower()}@{feed}",
            event=event,
            published=published,
        )
    except KeyError, ValidationError, RecursionError, OverflowError:
        raise BinanceDataError("invalid Binance microstructure stream payload") from None


class BinanceMicroRest:
    def __init__(
        self, client: BinanceSpotClient | BinanceFuturesClient, clock: ClockMonitor
    ) -> None:
        self.client = client
        self.clock = clock
        self.futures = isinstance(client, BinanceFuturesClient)
        self.prefix = "/fapi/v1/" if self.futures else "/api/v3/"

    async def probe(self) -> None:
        if isinstance(self.client, BinanceFuturesClient):
            await self.client.probe(self.clock)
        else:
            self.clock.read()
            generation = self.clock.generation
            reading = await self.client.server_clock_reading()
            _, tick = self.clock.read()
            if generation == self.clock.generation:
                self.clock.observe(
                    reading.exchange_at, reading.received_at, reading.request_rtt_ms, tick
                )

    async def _get(
        self,
        method: str,
        instrument: MicroInstrument,
        weight: int,
        **params: int,
    ) -> tuple[object, MicroReceipt]:
        if self.futures != (instrument.market == "usd-m-futures"):
            raise ValueError("REST client and instrument markets differ")
        generation = self.clock.qualified_generation()
        maximum = 2400 if self.futures else 6000
        resource = self.prefix + method
        if method == "historicalTrades":
            resource = "https://api.binance.com" + resource
        payload, received, _ = await self.client._request(
            resource,
            {"symbol": instrument.symbol, **params},
            spacing=weight * 60 / min(self.client._settings.weight_per_minute, maximum),
        )
        return payload, MicroReceipt(received, generation)

    async def depth(
        self, instrument: MicroInstrument, generation: str, limit: int
    ) -> MicroObservation:
        if self.futures:
            weights = {5: 2, 10: 2, 20: 2, 50: 2, 100: 5, 500: 10, 1000: 20}
            if limit not in weights:
                raise ValueError("unsupported USD-M snapshot depth")
            weight = weights[limit]
        else:
            if not 1 <= limit <= 5000:
                raise ValueError("unsupported Spot snapshot depth")
            weight = 5 if limit <= 100 else 25 if limit <= 500 else 50 if limit <= 1000 else 250
        payload, receipt = await self._get("depth", instrument, weight, limit=limit)
        try:
            row = wire_object(payload)
            data = BookSnapshot.model_validate(
                {
                    "update_id": row["lastUpdateId"],
                    "generation": generation,
                    "depth_limit": limit,
                    "bids": _levels(row["bids"], limit=limit),
                    "asks": _levels(row["asks"], limit=limit),
                }
            )
            return observe(
                instrument,
                data,
                self.clock,
                receipt,
                transport="rest",
                resource=self.prefix + "depth",
                event=_utc_ms(row["T"]) if "T" in row else None,
                published=_utc_ms(row["E"]) if "E" in row else None,
            )
        except KeyError, ValidationError, OverflowError:
            raise BinanceDataError("invalid Binance depth snapshot") from None

    async def trades(
        self,
        instrument: MicroInstrument,
        kind: TradeKind,
        *,
        start: int | None = None,
        limit: int = 1000,
    ) -> tuple[MicroObservation, ...]:
        if not 1 <= limit <= 1000 or (start is not None and start < 0):
            raise ValueError("invalid Binance trade page bounds")
        aggregate = kind == "aggregate_trade"
        if aggregate:
            method, weight = "aggTrades", 20 if self.futures else 4
        elif start is None:
            method, weight = "trades", 5 if self.futures else 25
        elif not self.futures:
            method, weight = "historicalTrades", 25
        else:
            raise ValueError("public USD-M individual trades have no ID pagination")
        params = {"limit": limit}
        if start is not None:
            params["fromId"] = start
        payload, receipt = await self._get(method, instrument, weight, **params)
        try:
            rows = wire_rows(payload)
            if len(rows) > limit:
                raise BinanceDataError("oversized Binance trades page")
            observations = []
            previous = start - 1 if start is not None else -1
            for raw in rows:
                row = wire_object(raw)
                data = _trade(row, aggregate=aggregate, stream=False)
                identifier = data.trade_id if isinstance(data, Trade) else data.aggregate_trade_id
                if identifier <= previous:
                    raise BinanceDataError("unordered Binance trades page")
                previous = identifier
                observations.append(
                    observe(
                        instrument,
                        data,
                        self.clock,
                        receipt,
                        transport="rest",
                        resource=self.prefix + method,
                        event=_utc_ms(row["T" if aggregate else "time"]),
                    )
                )
            return tuple(observations)
        except KeyError, ValidationError, OverflowError:
            raise BinanceDataError("invalid Binance trades payload") from None
