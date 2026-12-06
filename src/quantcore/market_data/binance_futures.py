"""Asynchronous REST collection for public Binance USD-M perpetuals."""

from collections.abc import AsyncIterator
from datetime import datetime, timedelta
from itertools import pairwise
from logging import Logger

import httpx
from pydantic import TypeAdapter, ValidationError

from quantcore.domain.futures import (
    CandleInterval,
    FundingRate,
    FuturesCandle,
    FuturesObservation,
    IndexPrice,
    InstrumentStatus,
    LongShortRatio,
    MarkPrice,
    MetricPeriod,
    OpenInterest,
    PerpetualInstrument,
    candle_end,
)
from quantcore.domain.ohlcv import UTCTimestamp
from quantcore.market_data.binance import (
    EPOCH,
    MILLISECOND,
    BinanceDataError,
    BinancePublicRest,
    RestRateLimiter,
    _utc_ms,
)
from quantcore.market_data.clock import ClockMonitor
from quantcore.market_data.futures_normalize import candle, observation, wire_object, wire_rows
from quantcore.settings import BinanceSettings

BASE_URL = "https://fapi.binance.com"
TIME = "/fapi/v1/time"
CATALOG = "/fapi/v1/exchangeInfo"
KLINES = "/fapi/v1/klines"
#: REST klines are stored as final only once this long has passed since their close.
KLINE_SETTLEMENT = timedelta(seconds=60)
FUNDING = "/fapi/v1/fundingRate"
OPEN_INTEREST = "/fapi/v1/openInterest"
OPEN_INTEREST_HISTORY = "/futures/data/openInterestHist"
PREMIUM_INDEX = "/fapi/v1/premiumIndex"
RATIOS = {
    "/futures/data/globalLongShortAccountRatio": "global_accounts",
    "/futures/data/topLongShortAccountRatio": "top_accounts",
    "/futures/data/topLongShortPositionRatio": "top_positions",
}
WEIGHTS = {TIME: 1, CATALOG: 1, OPEN_INTEREST: 1, PREMIUM_INDEX: 1, KLINES: 2}
_LIMITERS = (RestRateLimiter(), RestRateLimiter(), RestRateLimiter())
_TIMESTAMP = TypeAdapter(UTCTimestamp)
INTERVAL: TypeAdapter[CandleInterval] = TypeAdapter(CandleInterval)  # type: ignore[arg-type]
PERIOD: TypeAdapter[MetricPeriod] = TypeAdapter(MetricPeriod)  # type: ignore[arg-type]


class BinanceFuturesClient(BinancePublicRest):
    def __init__(
        self,
        settings: BinanceSettings,
        logger: Logger,
        *,
        transport: httpx.AsyncBaseTransport | None = None,
        limiters: tuple[RestRateLimiter, RestRateLimiter, RestRateLimiter] | None = None,
    ) -> None:
        shared = limiters or (
            _LIMITERS
            if transport is None
            else (RestRateLimiter(), RestRateLimiter(), RestRateLimiter())
        )
        super().__init__(
            settings, logger, base_url=BASE_URL, transport=transport, limiter=shared[0]
        )
        self._funding_quota, self._statistics_quota = shared[1:]

    async def _get(
        self, path: str, params: dict[str, str | int] | None = None
    ) -> tuple[object, datetime, float]:
        quota = None
        if path == FUNDING:
            quota = (self._funding_quota, 300 / 500)
        elif path == OPEN_INTEREST_HISTORY or path in RATIOS:
            quota = (self._statistics_quota, 300 / 1000)
        weight = WEIGHTS.get(path, 0)
        return await self._request(
            path,
            params,
            spacing=weight * 60 / min(self._settings.weight_per_minute, 2400),
            quota=quota,
        )

    async def probe(self, clock: ClockMonitor) -> datetime:
        clock.read()
        generation = clock.generation
        payload, received, rtt = await self._get(TIME)
        exchange = _utc_ms(wire_object(payload).get("serverTime"))
        _, tick = clock.read()
        if generation == clock.generation:
            clock.observe(exchange, received, rtt, tick)
        return exchange

    async def catalog(self, clock: ClockMonitor) -> tuple[FuturesObservation, ...]:
        generation = clock.qualified_generation()
        payload, received, _ = await self._get(CATALOG)
        observations: list[FuturesObservation] = []
        seen = set()
        try:
            for raw in wire_rows(wire_object(payload).get("symbols")):
                row = wire_object(raw)
                if not isinstance(row.get("contractType"), str):
                    raise BinanceDataError("missing Binance USD-M contract type")
                if row["contractType"] not in ("PERPETUAL", "TRADIFI_PERPETUAL"):
                    continue
                instrument = PerpetualInstrument.model_validate(
                    {
                        "symbol": row["symbol"],
                        "base_asset": row["baseAsset"],
                        "quote_asset": row["quoteAsset"],
                        "margin_asset": row["marginAsset"],
                        "contract_type": row["contractType"],
                    }
                )
                if instrument.symbol in seen:
                    raise BinanceDataError("duplicate Binance USD-M symbol")
                seen.add(instrument.symbol)
                data = InstrumentStatus.model_validate(
                    {
                        "status": row["status"],
                        "onboard_at": _utc_ms(row["onboardDate"]),
                    }
                )
                observations.append(
                    observation(instrument, data, "rest", CATALOG, received, clock, generation)
                )
        except KeyError, ValidationError, OverflowError:
            raise BinanceDataError("invalid Binance USD-M catalog") from None
        return tuple(observations)

    async def snapshots(
        self, instrument: PerpetualInstrument, clock: ClockMonitor
    ) -> tuple[FuturesObservation, ...]:
        observations: list[FuturesObservation] = []
        try:
            for path in (OPEN_INTEREST, PREMIUM_INDEX):
                generation = clock.qualified_generation()
                payload, received, _ = await self._get(path, {"symbol": instrument.symbol})
                row = self._symbol_row(payload, instrument)
                data = (
                    (OpenInterest.model_validate({"base_quantity": row["openInterest"]}),)
                    if path == OPEN_INTEREST
                    else (
                        MarkPrice.model_validate({"price": row["markPrice"]}),
                        IndexPrice.model_validate({"price": row["indexPrice"]}),
                    )
                )
                observations.extend(
                    observation(
                        instrument,
                        item,
                        "rest",
                        path,
                        received,
                        clock,
                        generation,
                        event=_utc_ms(row["time"]),
                    )
                    for item in data
                )
        except KeyError, ValidationError, OverflowError:
            raise BinanceDataError("invalid Binance USD-M snapshot") from None
        return tuple(observations)

    @staticmethod
    def _symbol_row(payload: object, instrument: PerpetualInstrument) -> dict[str, object]:
        row = wire_object(payload)
        if row.get("symbol") != instrument.symbol:
            raise BinanceDataError("mismatched Binance USD-M response symbol")
        return row

    async def history(
        self,
        resource: str,
        instrument: PerpetualInstrument,
        start: datetime,
        end: datetime,
        clock: ClockMonitor,
        *,
        interval: CandleInterval = "1m",
        period: MetricPeriod = "5m",
    ) -> AsyncIterator[tuple[FuturesObservation, ...]]:
        start, end = _TIMESTAMP.validate_python(start), _TIMESTAMP.validate_python(end)
        interval, period = INTERVAL.validate_python(interval), PERIOD.validate_python(period)
        if start < EPOCH or end <= start:
            raise ValueError("expected a nonempty UTC history window after the Unix epoch")
        if resource not in (FUNDING, KLINES, OPEN_INTEREST_HISTORY) and resource not in RATIOS:
            raise ValueError("unsupported Binance USD-M historical resource")
        cutoff = await self.probe(clock)
        end = min(end, cutoff)
        period_ms = (candle_end(EPOCH, period) - EPOCH) // MILLISECOND
        if resource not in (FUNDING, KLINES) and start < cutoff - timedelta(days=30):
            raise ValueError("Binance USD-M statistics are collected within the last 30 days")
        # Ceil both ends to preserve the requested half-open range on the wire.
        cursor = -((EPOCH - start) // MILLISECOND)
        stop = -((EPOCH - end) // MILLISECOND)
        while cursor < stop:
            if resource == KLINES:
                # A 28-day lower bound also works for calendar-month candles.
                span = (
                    28 * 86_400_000
                    if interval == "1M"
                    else (candle_end(EPOCH, interval) - EPOCH) // MILLISECOND
                )
                size, boundary = 499, min(stop, cursor + span * 499)
            elif resource == FUNDING:
                size, boundary = 200, stop
            else:
                size, boundary = 500, min(stop, cursor + period_ms * 500)
            params: dict[str, str | int] = {
                "symbol": instrument.symbol,
                "startTime": cursor,
                "endTime": boundary - 1,
                "limit": size,
            }
            if resource == KLINES:
                params["interval"] = interval
            elif resource != FUNDING:
                params["period"] = period
            generation = clock.qualified_generation()
            payload, received, _ = await self._get(resource, params)
            try:
                rows = wire_rows(payload)
                if len(rows) > size:
                    raise BinanceDataError("oversized Binance USD-M historical page")
                timestamps = [self._row_time(resource, raw, instrument) for raw in rows]
                if any(
                    not _utc_ms(cursor) <= stamp < _utc_ms(boundary) for stamp in timestamps
                ) or any(right < left for left, right in pairwise(timestamps)):
                    raise BinanceDataError("unordered or out-of-range Binance USD-M page")
                # Funding can publish Regular and Special rates at the same millisecond.
                # On a full page, reread the terminal timestamp before advancing past it.
                advance = boundary
                if resource == FUNDING and len(rows) == size:
                    terminal = timestamps[-1]
                    advance = (terminal - EPOCH) // MILLISECOND
                    if advance == cursor:
                        raise BinanceDataError("Binance USD-M funding page cannot advance safely")
                    rows = [
                        raw for raw, stamp in zip(rows, timestamps, strict=True) if stamp < terminal
                    ]
                    timestamps = [stamp for stamp in timestamps if stamp < terminal]
                page = []
                for raw, event in zip(rows, timestamps, strict=True):
                    data = self._historical_data(resource, raw, interval, period)
                    if isinstance(data, FuturesCandle):
                        event = data.end_at
                        # A candle that closed moments ago can still be served
                        # incomplete; leave it to a later collection (F3.3 finding).
                        if event + KLINE_SETTLEMENT > cutoff:
                            continue
                    page.append(
                        observation(
                            instrument,
                            data,
                            "rest",
                            resource,
                            received,
                            clock,
                            generation,
                            event=event,
                        )
                    )
            except IndexError, KeyError, ValidationError, OverflowError:
                raise BinanceDataError("invalid Binance USD-M historical payload") from None
            yield tuple(page)
            cursor = advance
            _, tick = clock.read()
            if cursor < stop and clock.status(tick).health != "healthy":
                await self.probe(clock)

    def _row_time(self, resource: str, raw: object, instrument: PerpetualInstrument) -> datetime:
        if resource == KLINES:
            return _utc_ms(wire_rows(raw)[0])
        row = self._symbol_row(raw, instrument)
        return _utc_ms(row["fundingTime" if resource == FUNDING else "timestamp"])

    @staticmethod
    def _historical_data(
        resource: str, raw: object, interval: CandleInterval, period: MetricPeriod
    ) -> FuturesCandle | FundingRate | OpenInterest | LongShortRatio:
        if resource == KLINES:
            fields = wire_rows(raw)
            if len(fields) != 12:
                raise BinanceDataError("invalid Binance USD-M historical candle")
            return candle(fields[:11], interval, final=True)
        row = wire_object(raw)
        if resource == FUNDING:
            return FundingRate.model_validate(
                {
                    "state": "applied",
                    "effective_at": _utc_ms(row["fundingTime"]),
                    "rate": row["fundingRate"],
                    "rate_type": row.get("rateType"),
                    "charge_mark_price": None
                    if row.get("markPrice") == ""
                    else row.get("markPrice"),
                }
            )
        if resource == OPEN_INTEREST_HISTORY:
            return OpenInterest.model_validate(
                {
                    "period": period,
                    "base_quantity": row["sumOpenInterest"],
                    "quote_notional": row.get("sumOpenInterestValue"),
                }
            )
        return LongShortRatio.model_validate(
            {
                "population": RATIOS[resource],
                "period": period,
                "ratio": row["longShortRatio"],
                "long_fraction": row["longAccount"],
                "short_fraction": row["shortAccount"],
            }
        )
