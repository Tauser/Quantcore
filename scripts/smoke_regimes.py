"""Classify F3.1 regimes on a frozen copy of real Spot candles (research only).

Spot candles stay blocked for confirmatory use (gate 1.6); this smoke checks
traceability, abstention and determinism on real prices, not predictive value.
"""

import argparse
import json
import math
import shutil
import sqlite3
import tempfile
from collections import Counter
from collections.abc import Callable
from contextlib import closing
from datetime import datetime, timedelta
from decimal import Decimal
from functools import partial
from hashlib import sha256
from pathlib import Path

from quantcore.domain.ohlcv import OHLCVCandle
from quantcore.intelligence.evidence import MarketEvidence
from quantcore.intelligence.regime_levels import (
    classify_breakout,
    classify_divergence,
    classify_levels,
)
from quantcore.intelligence.regime_mtf import combine_trends
from quantcore.intelligence.regime_trend import (
    TrendConfig,
    classify_momentum,
    classify_trend,
)
from quantcore.intelligence.regime_volatility import classify_volatility
from quantcore.intelligence.sensitivity import threshold_sensitivity
from quantcore.market_data.sqlite import SQLiteCandleStore
from quantcore.quantitative.contracts import SeriesId
from quantcore.quantitative.indicator_types import IndicatorBar

_STEPS = {"1s": timedelta(seconds=1), "1m": timedelta(minutes=1)}


def _bars(
    store: SQLiteCandleStore, digest: str, symbol: str, timeframe: str
) -> tuple[SeriesId, tuple[IndicatorBar, ...]]:
    rows = [row for row in store.read_series("binance", "spot", symbol, timeframe) if row.is_final]
    series = SeriesId(
        venue="binance",
        market="spot",
        instrument=symbol,
        source="sqlite-candles",
        dataset=f"final-ohlcv-{timeframe}",
        version="1",
        unit=symbol.split("/")[1],
    )
    bars = []
    for row in rows:
        available = (
            row.provenance.collected_at if isinstance(row, OHLCVCandle) else row.available_at
        )
        bars.append(
            IndicatorBar(
                open_at=row.key.open_time,
                end_at=row.end_time,
                available_at=max(available, row.end_time),
                open=row.open,
                high=row.high,
                low=row.low,
                close=row.close,
                base_volume=row.volume,
                reference=f"{digest[:16]}:{symbol}:{timeframe}:{row.key.open_time.isoformat()}",
            )
        )
    return series, tuple(bars)


def _reference_efficiency(bars: tuple[IndicatorBar, ...], period: int) -> float:
    closes = [float(bar.close) for bar in bars[-(period + 1) :]]
    path = sum(abs(b - a) for a, b in zip(closes, closes[1:], strict=False))
    return abs(closes[-1] - closes[0]) / path if path else 0.0


def _summary(evidence: MarketEvidence) -> dict[str, object]:
    return {
        "quality": evidence.quality,
        "state": evidence.state,
        "strength": str(evidence.strength) if evidence.strength is not None else None,
        "margin": str(evidence.margin) if evidence.margin is not None else None,
        "contradictions": list(evidence.contradictions),
        "explanation": evidence.explanation,
        "inputs": [
            [item.window_start.isoformat(), item.window_end.isoformat(), item.count]
            for item in evidence.inputs
        ],
        "first_reference": evidence.references[0] if evidence.references else None,
        "last_reference": evidence.references[-1] if evidence.references else None,
        "fingerprint": evidence.fingerprint(),
    }


def run(source: Path) -> dict[str, object]:
    digest = sha256(source.read_bytes()).hexdigest()
    with tempfile.TemporaryDirectory() as temp:
        copy = Path(temp) / "source.sqlite3"
        shutil.copyfile(source, copy)
        with closing(sqlite3.connect(copy)) as db:
            if db.execute("PRAGMA integrity_check").fetchone() != ("ok",):
                raise ValueError("SQLite integrity failure")
        store = SQLiteCandleStore(copy)
        report: dict[str, object] = {"source_sha256": digest, "nature": "research_only"}
        for symbol in ("BTC/USDT", "ETH/USDT"):
            series, minute = _bars(store, digest, symbol, "1m")
            fast_series, second = _bars(store, digest, symbol, "1s")
            cutoff: datetime = minute[-1].available_at
            second = tuple(bar for bar in second if bar.end_at <= cutoff)
            step = _STEPS["1m"]
            families: dict[str, Callable[..., MarketEvidence]] = {
                "trend": classify_trend,
                "momentum": classify_momentum,
                "volatility": classify_volatility,
                "levels": classify_levels,
                "breakout": classify_breakout,
                "divergence": classify_divergence,
            }
            results = {name: fn(minute, series, step, cutoff) for name, fn in families.items()}
            replay = {name: fn(minute, series, step, cutoff) for name, fn in families.items()}
            if any(results[n].fingerprint() != replay[n].fingerprint() for n in families):
                raise ValueError("replay is not deterministic")
            trend = results["trend"]
            if trend.quality == "valid":
                expected = _reference_efficiency(minute, TrendConfig().efficiency_period)
                observed = float(trend.measurement("efficiency_ratio"))
                if not math.isclose(expected, observed, rel_tol=1e-9, abs_tol=1e-12):
                    raise ValueError("efficiency ratio disagrees with the float reference")
            fast = classify_trend(second, fast_series, _STEPS["1s"], cutoff)
            mtf = combine_trends([fast, trend], cutoff)
            walk: Counter[str] = Counter()
            changes = 0
            previous = None
            for index in range(len(minute)):
                at = minute[index].available_at
                state = classify_trend(minute[: index + 1], series, step, at).state
                walk[state] += 1
                changes += previous is not None and state != previous and state != "unknown"
                previous = state
            sensitivity = threshold_sensitivity(
                partial(classify_trend, minute, series, step, cutoff),
                TrendConfig(),
                {
                    "adx_trend": [Decimal(20), Decimal(30)],
                    "adx_range": [Decimal(15), Decimal(24)],
                    "efficiency_trend": [Decimal("0.24"), Decimal("0.36")],
                    "efficiency_range": [Decimal("0.12"), Decimal("0.18")],
                },
            )
            report[symbol] = {
                "cutoff": cutoff.isoformat(),
                "minute_bars": len(minute),
                "second_bars": len(second),
                "results": {name: _summary(value) for name, value in results.items()},
                "trend_1s": _summary(fast),
                "multi_timeframe": _summary(mtf),
                "walk_forward_trend_states": dict(walk),
                "walk_forward_state_changes": changes,
                "trend_sensitivity": {
                    "base_state": sensitivity.base_state,
                    "stability": str(sensitivity.stability),
                    "points": [[p.parameter, p.value, p.state] for p in sensitivity.points],
                },
            }
    return report


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--sqlite", type=Path, default=Path("data/market-soak.sqlite3"))
    args = parser.parse_args()
    print(json.dumps(run(args.sqlite), indent=2, ensure_ascii=False))


if __name__ == "__main__":
    main()
