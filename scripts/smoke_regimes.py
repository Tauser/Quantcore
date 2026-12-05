"""Classify F3.1 regimes on frozen real candles (research only).

``--market spot`` reads a SQLite candle store; Spot candles stay blocked for
confirmatory use (gate 1.6). ``--market usd-m`` reads frozen JSONL exports of
Binance USD-M 1m klines; USD-M stays research-only (ADR 0008). The smoke checks
traceability, abstention, determinism and independent float references for the
efficiency ratio, ADX and RSI, not predictive value.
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

from quantcore.domain.futures import FuturesCandle, FuturesObservation
from quantcore.domain.ohlcv import OHLCVCandle
from quantcore.intelligence.evidence import MarketEvidence
from quantcore.intelligence.regime_levels import (
    classify_breakout,
    classify_divergence,
    classify_levels,
)
from quantcore.intelligence.regime_mtf import combine_trends
from quantcore.intelligence.regime_trend import (
    MomentumConfig,
    TrendConfig,
    classify_momentum,
    classify_trend,
)
from quantcore.intelligence.regime_volatility import classify_volatility
from quantcore.intelligence.sensitivity import threshold_sensitivity
from quantcore.market_data.sqlite import SQLiteCandleStore
from quantcore.quantitative.contracts import SeriesId
from quantcore.quantitative.indicator_types import IndicatorBar

_STEPS = {"1s": timedelta(seconds=1), "1m": timedelta(minutes=1), "5m": timedelta(minutes=5)}
_USDM = (
    Path(".artifacts/phase3.1-usdm/BTCUSDT-usdm-1m.jsonl"),
    Path(".artifacts/phase3.1-usdm/ETHUSDT-usdm-1m.jsonl"),
)
_TOLERANCE = {"rel_tol": 1e-9, "abs_tol": 1e-9}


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


def _usdm_bars(path: Path) -> tuple[str, SeriesId, tuple[IndicatorBar, ...], datetime]:
    raw = path.read_bytes()
    digest = sha256(raw).hexdigest()
    rows = [FuturesObservation.model_validate_json(line) for line in raw.splitlines() if line]
    instrument = rows[0].instrument
    candles = []
    for row in rows:
        data = row.data
        if (
            not isinstance(data, FuturesCandle)
            or not data.final
            or data.interval != "1m"
            or row.instrument != instrument
            or row.committed_at is None
        ):
            raise ValueError("snapshot mixes series or lacks final committed 1m candles")
        candles.append((data, row.committed_at))
    candles.sort(key=lambda item: item[0].open_at)
    series = SeriesId(
        venue="binance",
        market="usd-m",
        instrument=instrument.symbol,
        source=rows[0].resource,
        dataset="research-ohlcv-1m",
        version=str(candles[0][0].schema_version),
        unit=instrument.quote_asset,
    )
    bars = tuple(
        IndicatorBar(
            open_at=candle.open_at,
            end_at=candle.end_at,
            available_at=max(committed, candle.end_at),
            open=candle.open,
            high=candle.high,
            low=candle.low,
            close=candle.close,
            base_volume=candle.base_volume,
            reference=f"{digest[:16]}:{instrument.symbol}:1m:{candle.open_at.isoformat()}",
        )
        for candle, committed in candles
    )
    return digest, series, bars, max(bar.available_at for bar in bars)


def _aggregate(
    bars: tuple[IndicatorBar, ...], series: SeriesId, minutes: int
) -> tuple[SeriesId, tuple[IndicatorBar, ...]]:
    """Complete UTC-aligned buckets of contiguous 1m bars; partial buckets are dropped."""

    step = timedelta(minutes=minutes)
    buckets: dict[datetime, list[IndicatorBar]] = {}
    for bar in bars:
        start = bar.open_at - timedelta(minutes=bar.open_at.minute % minutes)
        buckets.setdefault(start.replace(second=0, microsecond=0), []).append(bar)
    result = []
    for start, group in sorted(buckets.items()):
        if len(group) != minutes or group[-1].end_at - group[0].open_at != step:
            continue
        result.append(
            IndicatorBar(
                open_at=start,
                end_at=start + step,
                available_at=max(bar.available_at for bar in group),
                open=group[0].open,
                high=max(bar.high for bar in group),
                low=min(bar.low for bar in group),
                close=group[-1].close,
                base_volume=sum((bar.base_volume for bar in group), Decimal(0)),
                reference=f"{group[0].reference}+{minutes}m",
            )
        )
    return series.model_copy(update={"dataset": f"{series.dataset}-agg-{minutes}m"}), tuple(result)


def _reference_efficiency(bars: tuple[IndicatorBar, ...], period: int) -> float:
    closes = [float(bar.close) for bar in bars[-(period + 1) :]]
    path = sum(abs(b - a) for a, b in zip(closes, closes[1:], strict=False))
    return abs(closes[-1] - closes[0]) / path if path else 0.0


def _wilder(values: list[float], period: int) -> list[float]:
    result = [sum(values[:period]) / period]
    for value in values[period:]:
        result.append(result[-1] + (value - result[-1]) / period)
    return result


def _reference_rsi(bars: tuple[IndicatorBar, ...], period: int) -> float:
    closes = [float(bar.close) for bar in bars]
    changes = [b - a for a, b in zip(closes, closes[1:], strict=False)]
    gain = _wilder([max(c, 0.0) for c in changes], period)[-1]
    loss = _wilder([max(-c, 0.0) for c in changes], period)[-1]
    return 100 * gain / (gain + loss)


def _reference_adx(bars: tuple[IndicatorBar, ...], period: int) -> float:
    """Textbook Wilder ADX in floats: summed seeds, DX seed mean, then smoothing."""

    tr: list[float] = []
    plus: list[float] = []
    minus: list[float] = []
    for previous, bar in zip(bars, bars[1:], strict=False):
        high, low, close = float(bar.high), float(bar.low), float(previous.close)
        tr.append(max(high, close) - min(low, close))
        rise, fall = high - float(previous.high), float(previous.low) - low
        plus.append(rise if rise > 0 and rise > fall else 0.0)
        minus.append(fall if fall > 0 and fall > rise else 0.0)
    sums = [sum(tr[:period]), sum(plus[:period]), sum(minus[:period])]
    dx = []
    for index in range(period - 1, len(tr)):
        if index >= period:
            sums = [
                total - total / period + value
                for total, value in zip(sums, (tr[index], plus[index], minus[index]), strict=True)
            ]
        dx.append(100 * abs(sums[1] - sums[2]) / (sums[1] + sums[2]))
    return _wilder(dx, period)[-1]


def _check_reference(name: str, expected: float, observed: Decimal) -> None:
    if not math.isclose(expected, float(observed), **_TOLERANCE):
        raise ValueError(f"{name} disagrees with the float reference: {expected} vs {observed}")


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


def _evaluate(
    series: SeriesId,
    minute: tuple[IndicatorBar, ...],
    cutoff: datetime,
    fast: tuple[SeriesId, tuple[IndicatorBar, ...], timedelta],
    walk_bars: tuple[IndicatorBar, ...],
) -> dict[str, object]:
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
    trend, momentum = results["trend"], results["momentum"]
    checked = []
    if trend.quality == "valid":
        config = TrendConfig()
        _check_reference(
            "efficiency ratio",
            _reference_efficiency(minute, config.efficiency_period),
            trend.measurement("efficiency_ratio"),
        )
        _check_reference("ADX", _reference_adx(minute, config.adx_period), trend.measurement("adx"))
        checked += ["efficiency_ratio", "adx"]
    if momentum.quality == "valid":
        period = MomentumConfig().rsi_period
        _check_reference("RSI", _reference_rsi(minute, period), momentum.measurement("rsi"))
        checked.append("rsi")
    fast_series, fast_bars, fast_step = fast
    other = classify_trend(fast_bars, fast_series, fast_step, cutoff)
    mtf = combine_trends([other, trend], cutoff)
    walk: Counter[str] = Counter()
    changes = 0
    previous = None
    for index in range(len(walk_bars)):
        at = walk_bars[index].available_at
        state = classify_trend(walk_bars[: index + 1], series, step, at).state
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
    return {
        "cutoff": cutoff.isoformat(),
        "minute_bars": len(minute),
        "window": [minute[0].open_at.isoformat(), minute[-1].end_at.isoformat()],
        f"{int(fast_step.total_seconds())}s_bars": len(fast_bars),
        "float_reference_checked": checked,
        "results": {name: _summary(value) for name, value in results.items()},
        f"trend_{int(fast_step.total_seconds())}s": _summary(other),
        "multi_timeframe": _summary(mtf),
        "walk_forward_trend_states": dict(walk),
        "walk_forward_state_changes": changes,
        "trend_sensitivity": {
            "base_state": sensitivity.base_state,
            "stability": str(sensitivity.stability),
            "points": [[p.parameter, p.value, p.state] for p in sensitivity.points],
        },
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
        report: dict[str, object] = {
            "market": "spot",
            "source_sha256": digest,
            "nature": "research_only",
        }
        for symbol in ("BTC/USDT", "ETH/USDT"):
            series, minute = _bars(store, digest, symbol, "1m")
            fast_series, second = _bars(store, digest, symbol, "1s")
            cutoff: datetime = minute[-1].available_at
            second = tuple(bar for bar in second if bar.end_at <= cutoff)
            report[symbol] = _evaluate(
                series, minute, cutoff, (fast_series, second, _STEPS["1s"]), minute
            )
    return report


def run_usdm(sources: tuple[Path, ...]) -> dict[str, object]:
    """USD-M REST history is committed after collection, so every bar becomes known at
    once. The point-in-time result uses the real commit times; the walk-forward replay
    assumes availability at the candle close and is labelled as such (research only)."""

    report: dict[str, object] = {
        "market": "usd-m",
        "nature": "research_only",
        "confirmatory": False,
        "walk_forward_availability": "assumed_at_candle_close",
    }
    for source in sources:
        digest, series, minute, cutoff = _usdm_bars(source)
        slow_series, slow = _aggregate(minute, series, 5)
        replayed = tuple(bar.model_copy(update={"available_at": bar.end_at}) for bar in minute)
        result = _evaluate(series, minute, cutoff, (slow_series, slow, _STEPS["5m"]), replayed)
        report[series.instrument] = {"source": str(source), "source_sha256": digest, **result}
    return report


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--market", choices=("spot", "usd-m"), default="spot")
    parser.add_argument("--sqlite", type=Path, default=Path("data/market-soak.sqlite3"))
    parser.add_argument("--jsonl", type=Path, action="append", help="USD-M snapshot (repeat)")
    args = parser.parse_args()
    report = run(args.sqlite) if args.market == "spot" else run_usdm(tuple(args.jsonl or _USDM))
    print(json.dumps(report, indent=2, ensure_ascii=False))


if __name__ == "__main__":
    main()
