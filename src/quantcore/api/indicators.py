"""The QuantCore indicators over the live candles of the panel (F10.3).

The same versioned engine used by research, fed with final candles fetched now and kept in
memory. The values are a screen aid: they are not point-in-time evidence and nothing reads
them back into strategy, risk, backtest or paper.
"""

import asyncio
from collections.abc import Sequence
from datetime import datetime, timedelta
from decimal import Decimal, InvalidOperation
from typing import Annotated, Any

from fastapi import APIRouter, Query

from quantcore.api.errors import invalid, not_found
from quantcore.api.market import interval_of, resolve, upstream
from quantcore.domain.ohlcv import OHLCVCandleV3
from quantcore.market_data.live_view import MAX_CANDLES, LiveMarket
from quantcore.quantitative.contracts import SeriesId
from quantcore.quantitative.indicator_types import IndicatorBar, Parameter
from quantcore.quantitative.indicators import REGISTRY, IndicatorWindow

# Drawn over the price; every other indicator gets its own pane.
OVERLAYS = frozenset(
    {
        "sma",
        "wma",
        "ema",
        "rma",
        "dema",
        "tema",
        "hma",
        "supertrend",
        "ichimoku",
        "parabolic_sar",
        "bollinger_bands",
        "keltner",
        "donchian",
        "rolling_vwap",
        "session_vwap",
    }
)
# Needs a point the screen cannot choose yet.
_UNSUPPORTED = frozenset({"anchored_vwap"})
# Not a line over time: a direction flag, and a copy of the close meant to be shifted back.
_HIDDEN = frozenset({"direction", "chikou_source"})
_MAX_PERIOD = 200  # cost grows with period times candles
# Formulas that recompute a window inside the window cost the most.
_HEAVY = frozenset({"hma", "historical_volatility", "realized_volatility"})
_MAX_HEAVY_PERIOD = 100
_CONCURRENT = 2  # the arithmetic holds the interpreter: more only queue behind each other
_YEAR = timedelta(days=365)


def _parameters(name: str, raw: Sequence[str], step: timedelta) -> dict[str, Parameter]:
    defaults = REGISTRY[name].defaults
    chosen: dict[str, Parameter] = {}
    if "periods_per_year" in defaults:
        chosen["periods_per_year"] = Decimal(_YEAR // step)  # crypto trades all year
    for item in raw:
        key, _, text = item.partition(":")
        if key not in defaults or key == "periods_per_year":
            raise invalid("unknown indicator parameter")
        try:
            value: Parameter = int(text) if isinstance(defaults[key], int) else Decimal(text)
        except ValueError, InvalidOperation:
            raise invalid("indicator parameters are numbers") from None
        top = _MAX_HEAVY_PERIOD if name in _HEAVY else _MAX_PERIOD
        if (isinstance(value, Decimal) and not value.is_finite()) or not 0 <= value <= top:
            raise invalid(f"indicator parameters are between 0 and {top}")
        chosen[key] = value
    return chosen


def _compute(
    window: IndicatorWindow, candles: Sequence[OHLCVCandleV3], as_of: datetime
) -> list[dict[str, Any]]:
    points = []
    for row in candles:
        stats = row.statistics
        bar = IndicatorBar(
            open_at=row.key.open_time,
            end_at=row.end_time,
            available_at=as_of,
            open=row.open,
            high=row.high,
            low=row.low,
            close=row.close,
            base_volume=row.volume,
            quote_volume=None if stats is None else stats.quote_volume,
            reference=f"rest:{row.key.open_time.isoformat()}",
        )
        result = window.advance(bar, as_of=as_of)
        if result.quality == "valid":
            points.append(
                {
                    "open_at": row.key.open_time.isoformat(),
                    "values": {
                        v.component: str(v.value)
                        for v in result.values
                        if v.component not in _HIDDEN
                    },
                }
            )
    return points


def build_indicator_router(market: LiveMarket) -> APIRouter:
    router = APIRouter()
    slots = asyncio.Semaphore(_CONCURRENT)

    @router.get("/market/indicators")
    async def catalogue() -> list[dict[str, Any]]:
        return [
            {
                "name": name,
                "formula": spec.formula,
                "version": spec.version,
                "overlay": name in OVERLAYS,
                "parameters": {
                    key: str(value)
                    for key, value in spec.defaults.items()
                    if key not in ("periods_per_year", "approximate")
                },
            }
            for name, spec in REGISTRY.items()
            if name not in _UNSUPPORTED
        ]

    @router.get("/market/indicators/{symbol}/{timeframe}/{name}")
    async def values(
        symbol: str,
        timeframe: str,
        name: str,
        p: Annotated[list[str] | None, Query(max_length=6)] = None,
        limit: Annotated[int, Query(ge=50, le=MAX_CANDLES)] = 700,
    ) -> dict[str, Any]:
        if name not in REGISTRY or name in _UNSUPPORTED:
            raise not_found("indicator")
        interval = interval_of(timeframe)
        step = timedelta(milliseconds=interval.duration_ms)
        parameters = _parameters(name, p or [], step)
        found = await resolve(market, symbol)
        series = SeriesId(
            venue="binance",
            market="spot",
            instrument=f"{found.base_asset}/{found.quote_asset}",
            source="rest",
            dataset="klines",
            version="1",
            unit=found.quote_asset,
        )
        try:
            window = IndicatorWindow(
                name,
                series,
                step,
                parameters=parameters,
                base_unit=found.base_asset,
            )
        except ValueError:
            raise invalid("incompatible indicator parameters") from None
        candles = await upstream(market.candles(found, interval, limit=limit))
        final = [c for c in candles if c.is_final]
        if not final:
            return {"items": []}
        # One cutoff for the whole page: everything was received by now.
        as_of = max(max(c.available_at, c.end_time) for c in final if c.available_at)
        async with slots:
            points = await asyncio.to_thread(_compute, window, final, as_of)
        return {"items": points, "version": REGISTRY[name].version}

    return router
