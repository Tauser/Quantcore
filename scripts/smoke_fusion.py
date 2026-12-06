"""F3.6 smoke: Market Fusion v1 on evidence computed from real Binance/OKX data.

Research only. The evidence comes from frozen real stores already audited by the
F3.1–F3.5 smokes; nothing here is a confirmatory reading or a predictive claim.

* ``--candles`` (F3.5 backfill, Binance Spot 5m, about 60 days): price regimes,
  candle anomalies, session activity and the absent contracts (external flows,
  expiries) at walk-forward cutoffs. The backfill was collected after the fact, so
  each candle is assumed visible ``_DELAY`` after its close (as in the F3.5 smoke).
  The exchange calendars were read in December 2026, so every cutoff here has no
  point-in-time calendar: event risk is ``unknown`` by construction.
* ``--day-binance``/``--day-okx``/``--derivatives`` (F3.4/F3.3 stores, 2026-12-05):
  1m regimes, Binance x OKX divergence and USD-M positioning at intraday cutoffs.

Checks: deterministic replay, invariance to republication and input order, later
versions not changing an earlier cutoff, factor dependence on a development span
against a holdout span, methodology sensitivity, a descriptive forward-return table
(to register false positives, not to validate) and a benchmark of the fusion step.
"""

import argparse
import json
import random
import sys
import time
import tracemalloc
from collections import Counter
from collections.abc import Callable, Sequence
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from hashlib import sha256
from pathlib import Path

from quantcore.intelligence.anomaly_candles import (
    classify_fair_value_gap,
    classify_spike,
    classify_stop_hunt,
)
from quantcore.intelligence.cross_venue import classify_cross_venue, classify_volume_share
from quantcore.intelligence.derivatives_stress import EXPIRY_KINDS, expiry_evidence
from quantcore.intelligence.evidence import MarketEvidence
from quantcore.intelligence.flow_external import EXTERNAL_FLOWS, external_flow_evidence
from quantcore.intelligence.fusion import (
    FusionMethodology,
    FusionReport,
    FusionRequest,
    UniverseMember,
    fuse,
)
from quantcore.intelligence.fusion_dependence import factor_dependence, fusion_sensitivity
from quantcore.intelligence.regime_levels import (
    classify_breakout,
    classify_divergence,
    classify_levels,
)
from quantcore.intelligence.regime_mtf import combine_trends
from quantcore.intelligence.regime_trend import classify_momentum, classify_trend
from quantcore.intelligence.regime_volatility import classify_volatility
from quantcore.intelligence.segment import visible_segment
from quantcore.intelligence.session_metrics import classify_session_activity
from quantcore.market_data.sqlite import SQLiteCandleStore
from quantcore.quantitative.contracts import SeriesId
from quantcore.quantitative.indicator_types import IndicatorBar

_DELAY = timedelta(seconds=2)
_FIVE = timedelta(minutes=5)
_MINUTE = timedelta(minutes=1)
_HOUR = timedelta(hours=1)
_REGIME_BARS = 600
_SESSION_DAYS = 16
UNIVERSE = (
    UniverseMember(asset="BTC", instruments=("BTC/USDT", "BTCUSDT", "BTC")),
    UniverseMember(asset="ETH", instruments=("ETH/USDT", "ETHUSDT", "ETH")),
)
SYMBOLS = {"BTC/USDT": "BTC", "ETH/USDT": "ETH"}
_GRID: dict[str, Sequence[object]] = {
    "conflict_threshold": [Decimal("0.34"), Decimal("0.67")],
    "min_coverage": [Decimal("0.25"), Decimal("0.75")],
    "coverage_tolerance": [Decimal(0), Decimal("0.5")],
    "max_factor_share": [Decimal("0.34"), Decimal(1)],
    "blocking_risk": ["elevated"],
    "min_independent_sources": [1],
}
# What-if: the same evidence fused while accepting one observation population, to
# exercise the ranking on real data. Not the v1 methodology; reported separately.
WHAT_IF = FusionMethodology(version="1-whatif-single-population", min_independent_sources=1)


def _bars(path: Path, venue: str, symbol: str, timeframe: str) -> list[IndicatorBar]:
    store = SQLiteCandleStore(path)
    bars = []
    for row in store.read_series(venue, "spot", symbol, timeframe):
        if not row.is_final:
            continue
        bars.append(
            IndicatorBar(
                open_at=row.key.open_time,
                end_at=row.end_time,
                available_at=row.end_time + _DELAY,
                open=row.open,
                high=row.high,
                low=row.low,
                close=row.close,
                base_volume=row.volume,
                reference=f"{venue}:{symbol}:{timeframe}:{row.key.open_time.isoformat()}",
            )
        )
    if not bars:
        raise ValueError(f"no final {timeframe} candles for {venue} {symbol}")
    del store
    return bars


def _series(venue: str, symbol: str, dataset: str) -> SeriesId:
    return SeriesId(
        venue=venue,
        market="spot",
        instrument=symbol,
        source="sqlite-candles",
        dataset=dataset,
        version="1",
        unit=symbol.split("/")[1],
    )


def _hourly(bars: Sequence[IndicatorBar]) -> list[IndicatorBar]:
    """Complete UTC hours of contiguous 5m bars; partial hours are dropped."""

    buckets: dict[datetime, list[IndicatorBar]] = {}
    for bar in bars:
        buckets.setdefault(bar.open_at.replace(minute=0, second=0, microsecond=0), []).append(bar)
    result = []
    for start, group in sorted(buckets.items()):
        if len(group) != 12 or group[-1].end_at - group[0].open_at != _HOUR:
            continue
        result.append(
            IndicatorBar(
                open_at=start,
                end_at=start + _HOUR,
                available_at=max(bar.available_at for bar in group),
                open=group[0].open,
                high=max(bar.high for bar in group),
                low=min(bar.low for bar in group),
                close=group[-1].close,
                base_volume=sum((bar.base_volume for bar in group), Decimal(0)),
                reference=f"{group[0].reference}+1h",
            )
        )
    return result


def _visible(bars: Sequence[IndicatorBar], as_of: datetime, limit: int) -> list[IndicatorBar]:
    return [bar for bar in bars if bar.end_at <= as_of][-limit:]


def _regimes(
    bars: Sequence[IndicatorBar], series: SeriesId, step: timedelta, as_of: datetime
) -> list[MarketEvidence]:
    visible = _visible(bars, as_of, _REGIME_BARS)
    result = [
        fn(visible, series, step, as_of)
        for fn in (
            classify_trend,
            classify_momentum,
            classify_volatility,
            classify_levels,
            classify_breakout,
            classify_divergence,
        )
    ]
    segment = visible_segment(visible, series, step, as_of, required=1, stale_after=2)
    result += [classify_spike(segment), classify_stop_hunt(segment)]
    result.append(classify_fair_value_gap(segment))
    return result


def _absent(asset: str, as_of: datetime) -> list[MarketEvidence]:
    return [
        external_flow_evidence(kind, instrument=asset, as_of=as_of, horizon=_FIVE)
        for kind in EXTERNAL_FLOWS
    ] + [
        expiry_evidence(kind, instrument=asset, as_of=as_of, horizon=_FIVE) for kind in EXPIRY_KINDS
    ]


class _Candles:
    """Evidence of the 60-day 5m backfill for one symbol."""

    def __init__(self, path: Path, symbol: str) -> None:
        self.symbol = symbol
        self.bars = _bars(path, "binance", symbol, "5m")
        self.hours = _hourly(self.bars)
        self.series = _series("binance", symbol, "final-ohlcv-5m")
        self.hour_series = _series("binance", symbol, "final-ohlcv-5m-agg-1h")

    def evidence(self, as_of: datetime) -> list[MarketEvidence]:
        result = _regimes(self.bars, self.series, _FIVE, as_of)
        hourly = classify_trend(_visible(self.hours, as_of, 200), self.hour_series, _HOUR, as_of)
        result += [hourly, combine_trends([result[0], hourly], as_of)]
        session = [b for b in self.bars if as_of - timedelta(days=_SESSION_DAYS) <= b.open_at]
        segment = visible_segment(
            _visible(session, as_of, 10**6), self.series, _FIVE, as_of, required=1, stale_after=2
        )
        result.append(classify_session_activity(segment))
        return result + _absent(SYMBOLS[self.symbol], as_of)

    def close_at(self, moment: datetime) -> Decimal | None:
        for bar in reversed(self.bars):
            if bar.end_at <= moment:
                return bar.close if moment - bar.end_at < _FIVE else None
        return None


def _summary(report: FusionReport) -> dict[str, object]:
    return {
        "as_of": report.request.as_of.isoformat(),
        "ranking": list(report.ranking),
        "fingerprint": report.fingerprint(),
        "assets": {
            a.asset: {
                "status": a.status,
                "rank": a.rank,
                "direction_index": None
                if a.direction_index is None
                else f"{a.direction_index:.2f}",
                "coverage": str(a.coverage),
                "independent_sources": a.independent_sources,
                "conflict": None if a.conflict is None else f"{a.conflict:.3f}",
                "uncertainty": f"{a.uncertainty:.2f}",
                "favorable": list(a.favorable),
                "unfavorable": list(a.unfavorable),
                "risks": {r.dimension: r.level for r in a.risks},
                "risk_reasons": {r.dimension: list(r.reasons) for r in a.risks if r.reasons},
                "fragility": list(a.fragility),
                "contradictions": list(a.contradictions),
                "missing": list(a.missing),
                "abstention": list(a.abstention),
                "scenarios": [[s.name, f"{s.support:.1f}"] for s in a.scenarios],
                "valid_until": a.valid_until.isoformat() if a.valid_until else None,
                "invalidation": list(a.invalidation),
                "regimes": list(a.regimes),
                "evidence_used": len(a.evidence),
                "discarded": dict(Counter(d.reason for d in a.discarded)),
            }
            for a in report.assessments
        },
    }


def _percentiles(values: Sequence[float]) -> dict[str, float]:
    ordered = sorted(values)

    def at(q: float) -> float:
        return round(ordered[min(len(ordered) - 1, int(q * (len(ordered) - 1) + 0.5))], 3)

    return {"p50": at(0.5), "p95": at(0.95), "p99": at(0.99), "max": round(ordered[-1], 3)}


def _checks(request: FusionRequest, items: list[MarketEvidence], report: FusionReport) -> None:
    fingerprint = report.fingerprint()
    if fuse(request, items).fingerprint() != fingerprint:
        raise ValueError("fusion replay differs")
    shuffled = items[:]
    random.Random(request.as_of.timestamp()).shuffle(shuffled)
    if fuse(request, shuffled + items[: len(items) // 2]).fingerprint() != fingerprint:
        raise ValueError("fusion depends on input order or republication")


def _profile(reports: Sequence[FusionReport]) -> dict[str, object]:
    statuses: Counter[str] = Counter()
    reasons: Counter[str] = Counter()
    missing: Counter[str] = Counter()
    risks: Counter[str] = Counter()
    contradictions: Counter[str] = Counter()
    discarded: Counter[str] = Counter()
    rankings: Counter[str] = Counter()
    indices: list[float] = []
    for report in reports:
        rankings[">".join(report.ranking) or "(none)"] += 1
        for a in report.assessments:
            statuses[a.status] += 1
            reasons.update(a.abstention)
            missing.update(a.missing)
            risks.update(f"{r.dimension}:{r.level}" for r in a.risks)
            contradictions.update(c.split(":", 1)[0] for c in a.contradictions)
            discarded.update(d.reason for d in a.discarded)
            if a.direction_index is not None:
                indices.append(float(a.direction_index))
    return {
        "cutoffs": len(reports),
        "assessments": sum(statuses.values()),
        "statuses": dict(statuses),
        "abstention_reasons": dict(reasons.most_common()),
        "rankings": dict(rankings.most_common()),
        "risk_levels": dict(sorted(risks.items())),
        "missing": dict(missing.most_common()),
        "contradictions_by_source": dict(contradictions.most_common(15)),
        "discarded": dict(discarded),
        "direction_index": _percentiles(indices) if indices else None,
    }


def _forward(
    reports: Sequence[FusionReport], candles: dict[str, _Candles], horizons: Sequence[timedelta]
) -> dict[str, object]:
    """Sign agreement of the index with later returns: descriptive, not a validation."""

    table: dict[str, dict[str, int]] = {}
    for horizon in horizons:
        counts: Counter[str] = Counter()
        for report in reports:
            for a in report.assessments:
                if a.direction_index is None or a.direction_index == 0:
                    continue
                source = candles[next(s for s, x in SYMBOLS.items() if x == a.asset)]
                start = source.close_at(a.as_of)
                end = source.close_at(a.as_of + horizon)
                if start is None or end is None or end == start:
                    continue
                agree = (a.direction_index > 0) == (end > start)
                group = "ranked" if a.status == "ranked" else "abstained"
                counts[f"{group}:{'agree' if agree else 'false_positive'}"] += 1
        table[f"{int(horizon.total_seconds() // 60)}m"] = dict(sorted(counts.items()))
    return table


def candles_mode(path: Path, every: timedelta) -> dict[str, object]:
    candles = {symbol: _Candles(path, symbol) for symbol in SYMBOLS}
    first = max(c.bars[0].open_at for c in candles.values()) + timedelta(days=_SESSION_DAYS)
    last = min(c.bars[-1].end_at for c in candles.values()) - timedelta(hours=4)
    cutoffs = []
    moment = first.replace(hour=0, minute=0) + _DELAY
    while moment <= last:
        cutoffs.append(moment)
        moment += every
    reports: list[FusionReport] = []
    what_if: list[FusionReport] = []
    build: list[float] = []
    fusion: list[float] = []
    evidence_counts: Counter[str] = Counter()
    first_items: list[MarketEvidence] = []
    tracemalloc.start()
    for index, as_of in enumerate(cutoffs):
        started = time.perf_counter()
        items = [e for c in candles.values() for e in c.evidence(as_of)]
        build.append(time.perf_counter() - started)
        evidence_counts.update(f"{e.method}:{e.quality}" for e in items)
        request = FusionRequest(as_of=as_of, market="spot", horizon=_FIVE, universe=UNIVERSE)
        started = time.perf_counter()
        report = fuse(request, items)
        fusion.append(time.perf_counter() - started)
        _checks(request, items, report)
        what_if.append(fuse(request.model_copy(update={"methodology": WHAT_IF}), items))
        if index == 0:
            first_items = items
        elif index == 1:
            # Versions published after the first cutoff must not change it.
            earlier = FusionRequest(
                as_of=cutoffs[0], market="spot", horizon=_FIVE, universe=UNIVERSE
            )
            if fuse(earlier, first_items + items).fingerprint() != reports[0].fingerprint():
                raise ValueError("a later version changed an earlier cutoff")
        reports.append(report)
    _, peak = tracemalloc.get_traced_memory()
    tracemalloc.stop()
    split = cutoffs[len(cutoffs) // 2]
    dependence = factor_dependence(reports, split)
    sample = reports[-1]
    sample_items = [e for c in candles.values() for e in c.evidence(sample.request.as_of)]
    stability = []
    for report in reports[:: max(1, len(reports) // 12)]:
        items = [e for c in candles.values() for e in c.evidence(report.request.as_of)]
        result = fusion_sensitivity(
            lambda m, r=report.request, i=items: fuse(r.model_copy(update={"methodology": m}), i),
            FusionMethodology(),
            _GRID,
        )
        stability.append(
            {
                "as_of": report.request.as_of.isoformat(),
                "stability": None if result.stability is None else f"{result.stability:.3f}",
                "changed": [
                    [p.parameter, p.value, list(p.ranking or ()), [s for _, s in p.statuses or ()]]
                    for p in result.points
                    if (p.ranking, p.statuses) != (result.base_ranking, result.base_statuses)
                ],
            }
        )
    return {
        "source": {
            "path": str(path),
            "sha256": sha256(path.read_bytes()).hexdigest(),
            "bars_5m": {s: len(c.bars) for s, c in candles.items()},
            "span": [
                min(c.bars[0].open_at for c in candles.values()).isoformat(),
                max(c.bars[-1].end_at for c in candles.values()).isoformat(),
            ],
            "assumed_visibility": f"close + {_DELAY.total_seconds()} s (backfill)",
            "calendars": "read 2026-12-06: no point-in-time calendar at these cutoffs",
        },
        "cutoffs": [cutoffs[0].isoformat(), cutoffs[-1].isoformat(), len(cutoffs)],
        "every": str(every),
        "evidence_states": dict(sorted(evidence_counts.items())),
        "profile": _profile(reports),
        "checks": "replay, order, republication and later-version invariance ok at every cutoff",
        "dependence_split": split.isoformat(),
        "dependence": [
            {
                "pair": [d.left, d.right],
                "development": None if d.development is None else f"{d.development:.3f}",
                "development_samples": d.development_samples,
                "holdout": None if d.holdout is None else f"{d.holdout:.3f}",
                "holdout_samples": d.holdout_samples,
                "dependent": d.dependent,
                "stable": d.stable,
            }
            for d in dependence
        ],
        "sensitivity": stability,
        "forward_sign_descriptive": _forward(reports, candles, (_HOUR, timedelta(hours=4))),
        "what_if_single_population": {
            "methodology": WHAT_IF.version,
            "profile": _profile(what_if),
            "forward_sign_descriptive": _forward(what_if, candles, (_HOUR, timedelta(hours=4))),
            "first_ranked": next(
                (_summary(r) for r in what_if if r.ranking), "no cutoff produced a ranking"
            ),
        },
        "benchmark": {
            "evidence_build_s": _percentiles(build),
            "fusion_s": _percentiles(fusion),
            "evidence_per_cutoff": len(sample_items),
            "tracemalloc_peak_mib": round(peak / 2**20, 2),
            "python": sys.version.split()[0],
        },
        "last_cutoff": _summary(sample),
        "first_ranked": next(
            (_summary(r) for r in reports if r.ranking), "no cutoff produced a ranking"
        ),
    }


def _derivatives(path: Path | None) -> Callable[[str, datetime], list[MarketEvidence]]:
    if path is None:
        return lambda symbol, as_of: []
    from smoke_derivatives_intelligence import _five_minute, _Rows

    from quantcore.market_data.futures_sqlite import SQLiteFuturesStore

    store = SQLiteFuturesStore(path)

    def derive(symbol: str, as_of: datetime) -> list[MarketEvidence]:
        # Rows committed later are rewritten to their period close (F3.3 walk-forward).
        rows = _Rows(store, symbol.replace("/", ""), as_of + timedelta(days=1)).assumed()
        return list(_five_minute(rows, as_of).values())

    return derive


def day_mode(binance: Path, okx: Path, derivatives: Path | None) -> dict[str, object]:
    venues = {
        symbol: {
            "binance": _bars(binance, "binance", symbol, "1m"),
            "okx": _bars(okx, "okx", symbol, "1m"),
        }
        for symbol in SYMBOLS
    }
    derive = _derivatives(derivatives)

    end = min(v[-1].end_at for pair in venues.values() for v in pair.values())
    start = max(v[0].open_at for pair in venues.values() for v in pair.values())
    cutoffs = []
    moment = start + timedelta(hours=10) + _DELAY
    while moment <= end:
        cutoffs.append(moment)
        moment += timedelta(minutes=30)
    reports = []
    what_if = []
    states: Counter[str] = Counter()
    for as_of in cutoffs:
        items: list[MarketEvidence] = []
        for symbol, pair in venues.items():
            series = {v: _series(v, symbol, "final-ohlcv-1m") for v in pair}
            items += _regimes(pair["binance"], series["binance"], _MINUTE, as_of)
            segments = {
                v: visible_segment(
                    _visible(b, as_of, 200), series[v], _MINUTE, as_of, required=1, stale_after=2
                )
                for v, b in pair.items()
            }
            items.append(classify_cross_venue(segments["binance"], segments["okx"]))
            items.append(classify_volume_share(segments["binance"], segments["okx"]))
            items += derive(symbol, as_of)
            items += _absent(SYMBOLS[symbol], as_of)
        states.update(f"{e.method}:{e.quality}" for e in items)
        request = FusionRequest(as_of=as_of, market="spot", horizon=_FIVE, universe=UNIVERSE)
        report = fuse(request, items)
        _checks(request, items, report)
        reports.append(report)
        what_if.append(fuse(request.model_copy(update={"methodology": WHAT_IF}), items))
    return {
        "sources": {
            str(p): sha256(p.read_bytes()).hexdigest()
            for p in (binance, okx, *([derivatives] if derivatives else []))
        },
        "cutoffs": [cutoffs[0].isoformat(), cutoffs[-1].isoformat(), len(cutoffs)],
        "derivatives_visibility": "commit rewritten to the period close (F3.3 walk-forward)",
        "evidence_states": dict(sorted(states.items())),
        "profile": _profile(reports),
        "checks": "replay, order and republication invariance ok at every cutoff",
        "what_if_single_population": _profile(what_if),
        "last_cutoff": _summary(reports[-1]),
    }


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--candles", type=Path)
    parser.add_argument("--every-hours", type=int, default=4)
    parser.add_argument("--day-binance", type=Path)
    parser.add_argument("--day-okx", type=Path)
    parser.add_argument("--derivatives", type=Path)
    parser.add_argument("--out", type=Path, required=True)
    args = parser.parse_args()
    output: dict[str, object] = {
        "status": "research_only; ordinal indices, not probabilities; no strategy signal",
        "generated_at": datetime.now(UTC).isoformat(),
    }
    if args.candles:
        output["candles_5m"] = candles_mode(args.candles, timedelta(hours=args.every_hours))
    if args.day_binance and args.day_okx:
        output["day_1m"] = day_mode(args.day_binance, args.day_okx, args.derivatives)
    args.out.parent.mkdir(parents=True, exist_ok=True)
    args.out.write_text(json.dumps(output, indent=2, default=str), encoding="utf-8")
    for name in ("candles_5m", "day_1m"):
        if name in output:
            profile = output[name]["profile"]  # type: ignore[index]
            print(name, json.dumps({k: profile[k] for k in ("cutoffs", "statuses")}))


if __name__ == "__main__":
    main()
