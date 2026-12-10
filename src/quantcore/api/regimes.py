"""Regimes over live candles and the market calendar, for the panel (F10.5).

The F3 classifiers and calendars as they are, run on what was just received. The result is a
screen reading: descriptive, not a forecast, not point-in-time evidence and not consumed by
strategy, risk, backtest or paper.
"""

import asyncio
from collections.abc import Sequence
from datetime import UTC, datetime, timedelta
from typing import Any

from fastapi import APIRouter

from quantcore.api.market import resolve, upstream
from quantcore.intelligence.market_calendar import market_status, trading_sessions
from quantcore.intelligence.market_calendars_data import OFFICIAL_CALENDARS
from quantcore.intelligence.regime_levels import (
    classify_breakout,
    classify_divergence,
    classify_levels,
)
from quantcore.intelligence.regime_trend import classify_momentum, classify_trend
from quantcore.intelligence.regime_volatility import classify_volatility
from quantcore.intelligence.session_calendar import CONVENTIONS, sessions_at
from quantcore.market_data.binance import SpotInterval
from quantcore.market_data.live_view import LiveMarket
from quantcore.quantitative.contracts import SeriesId
from quantcore.quantitative.indicator_types import IndicatorBar

TIMEFRAMES = ("15m", "1h", "4h", "1d")
_CLASSIFIERS = (
    classify_trend,
    classify_momentum,
    classify_volatility,
    classify_levels,
    classify_breakout,
    classify_divergence,
)
_BARS = 500


def _classify(
    bars: Sequence[IndicatorBar], series: SeriesId, step: timedelta, as_of: datetime
) -> list[dict[str, Any]]:
    found = []
    for classifier in _CLASSIFIERS:
        evidence = classifier(bars, series, step, as_of)
        data = evidence.model_dump(mode="json")
        found.append(
            {
                key: data[key]
                for key in (
                    "family",
                    "method",
                    "method_version",
                    "state",
                    "quality",
                    "strength",
                    "measurements",
                    "contradictions",
                )
            }
        )
    return found


def build_regime_router(market: LiveMarket) -> APIRouter:
    router = APIRouter()

    @router.get("/market/regimes/{symbol}")
    async def regimes(symbol: str) -> dict[str, Any]:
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
        timeframes: list[dict[str, Any]] = []
        for name in TIMEFRAMES:
            interval = SpotInterval.parse(name)
            candles = await upstream(market.candles(found, interval, limit=_BARS))
            final = [c for c in candles if c.is_final and c.available_at is not None]
            if not final:
                timeframes.append({"timeframe": name, "evidence": []})
                continue
            as_of = max(max(c.available_at, c.end_time) for c in final if c.available_at)
            bars = [
                IndicatorBar(
                    open_at=c.key.open_time,
                    end_at=c.end_time,
                    available_at=as_of,
                    open=c.open,
                    high=c.high,
                    low=c.low,
                    close=c.close,
                    base_volume=c.volume,
                    reference=f"rest:{c.key.open_time.isoformat()}",
                )
                for c in final
            ]
            step = timedelta(milliseconds=interval.duration_ms)
            evidence = await asyncio.to_thread(_classify, bars, series, step, as_of)
            timeframes.append({"timeframe": name, "evidence": evidence})
        return {
            "timeframes": timeframes,
            "note": "descriptive regimes with development thresholds; not a forecast or a signal",
        }

    @router.get("/calendar")
    def calendar() -> dict[str, Any]:
        now = datetime.now(UTC)
        exchanges = []
        for item in OFFICIAL_CALENDARS:
            status = market_status(item, now)
            upcoming: list[dict[str, Any]] = []
            first = max(now.date() - timedelta(days=1), item.coverage_start)
            last = min(now.date() + timedelta(days=10), item.coverage_end)
            if first <= last:
                upcoming = [
                    {
                        "phase": s.phase,
                        "open_at": s.open_at.isoformat(),
                        "close_at": s.close_at.isoformat(),
                        "early_close": s.early_close,
                    }
                    for s in trading_sessions(item, first, last)
                    if s.close_at > now
                ][:5]
            exchanges.append({"exchange": item.exchange, "status": status, "sessions": upcoming})
        return {
            "as_of": now.isoformat(),
            "exchanges": exchanges,
            "crypto_sessions": {
                key: list(sessions_at(value, now)) for key, value in CONVENTIONS.items()
            },
            "note": "official calendars as read on 2026-12-06; crypto sessions are a convention",
        }

    return router
