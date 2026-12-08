"""05.4 smoke: Event Study Engine on the frozen real Binance Spot 5m backfill.

Research only. The backfill was collected after the fact and the protocols are frozen
after the data exist, so every study is declared ``retrospective`` and ``reconstructed``
(candles visible ``_DELAY`` after their close): the grade is *exploratory* and the verdict
is capped at ``inconclusive`` by construction; effects are shown, never claimed. The
point of the smoke is to run the whole protocol on real candles (holdout, matched
controls, placebos, sensitivity, family correction) and to say honestly what the data can
not support. EH-03 is not run: USD-M history covers 48 h and is ``research_only`` (ADR 0008).

Studies run: SES-01 (scheduled NYSE open), EH-05 (stop-hunt candidates and fair value
gaps, from candle evidence at hourly cutoffs).
"""

import argparse
import bisect
import json
import sqlite3
import time
from collections import Counter
from datetime import UTC, datetime, timedelta
from pathlib import Path

from quantcore.eventstudy.contracts import HypothesisProtocol, StudyEvent, freeze
from quantcore.eventstudy.engine import StudyData, StudyReport, conclude, estimate
from quantcore.eventstudy.series import SeriesView
from quantcore.eventstudy.studies import (
    EXTENSIONS,
    Windows,
    eh03_protocols,
    eh05_protocols,
    events_from_calendar,
    events_from_evidence,
    session_protocols,
)
from quantcore.intelligence.anomaly_candles import classify_fair_value_gap, classify_stop_hunt
from quantcore.intelligence.evidence import MarketEvidence
from quantcore.intelligence.market_calendar import current_events
from quantcore.intelligence.market_calendars_data import official_registry
from quantcore.intelligence.segment import visible_segment
from quantcore.market_data.sqlite import SQLiteCandleStore
from quantcore.quantitative.contracts import SeriesId
from quantcore.quantitative.indicator_types import IndicatorBar

_DELAY = timedelta(seconds=2)
STEP = timedelta(minutes=5)
_HISTORY = 200
SYMBOLS = ("BNB/USDT", "BTC/USDT", "ETH/USDT", "SOL/USDT", "XRP/USDT")
DEV_SHARE = 0.6
EH03_MIN_DEVELOPMENT = timedelta(days=14)
EH03_MIN_HOLDOUT = timedelta(days=14)


def _bars(store: SQLiteCandleStore, symbol: str) -> list[IndicatorBar]:
    bars = [
        IndicatorBar(
            open_at=row.key.open_time,
            end_at=row.end_time,
            available_at=row.end_time + _DELAY,
            open=row.open,
            high=row.high,
            low=row.low,
            close=row.close,
            base_volume=row.volume,
            reference=f"binance:{symbol}:5m:{row.key.open_time.isoformat()}",
        )
        for row in store.read_series("binance", "spot", symbol, "5m")
        if row.is_final
    ]
    if not bars:
        raise ValueError(f"no final 5m candles for {symbol}")
    return bars


def _series_id(symbol: str) -> SeriesId:
    return SeriesId(
        venue="binance",
        market="spot",
        instrument=symbol,
        source="sqlite-candles",
        dataset="final-ohlcv-5m",
        version="1",
        unit=symbol.split("/")[1],
    )


def _candle_evidence(bars: list[IndicatorBar], symbol: str, start: datetime, end: datetime):
    """Stop-hunt and fair-value-gap evidence at hourly cutoffs, newest 200 visible bars."""

    found: list[MarketEvidence] = []
    ends = [bar.end_at for bar in bars]
    cutoff = start.replace(minute=0, second=0, microsecond=0) + timedelta(hours=1)
    series = _series_id(symbol)
    while cutoff <= end:
        upto = bisect.bisect_right(ends, cutoff)
        window = bars[max(0, upto - _HISTORY) : upto]
        if len(window) >= 60:
            segment = visible_segment(
                window, series, STEP, cutoff + _DELAY, required=1, stale_after=2
            )
            found += [classify_stop_hunt(segment), classify_fair_value_gap(segment)]
        cutoff += timedelta(hours=1)
    return found


def _summary(report: StudyReport) -> dict[str, object]:
    e = report.estimate
    p = e.frozen.protocol

    def interval(period) -> dict[str, object] | None:
        i = period.interval
        return (
            None
            if i is None
            else {"low": str(i.low), "high": str(i.high), "n_resamples": i.resamples}
        )

    def period(item) -> dict[str, object]:
        return {
            "assigned": item.assigned,
            "retained": item.retained,
            "clusters": item.clusters,
            "exclusions": dict(item.exclusions),
            "effect": None if item.effect is None else f"{item.effect:.6E}",
            "interval": interval(item),
            "p_value": None if item.p_value is None else f"{item.p_value:.4f}",
            "undefined_reason": item.undefined_reason,
        }

    return {
        "protocol_id": p.protocol_id,
        "protocol_hash": e.frozen.protocol_hash,
        "grade": e.grade,
        "verdict": report.verdict,
        "uncapped_verdict": report.uncapped_verdict,
        "reasons": list(report.reasons),
        "raw_p": f"{report.raw_p:.4f}",
        "adjusted_p": f"{report.adjusted_p:.4f}",
        "input_events": e.input_events,
        "global_exclusions": dict(e.global_exclusions),
        "development": period(e.development),
        "holdout": period(e.holdout),
        "placebo": {
            "attempted": e.placebo.attempted,
            "effects": len(e.placebo.effects),
            "p_value": None if e.placebo.p_value is None else f"{e.placebo.p_value:.4f}",
            "undefined_reason": e.placebo.undefined_reason,
        },
        "sensitivity": [
            {
                "horizon": str(s.horizon),
                "clusters": s.clusters,
                "effect": None if s.effect is None else f"{s.effect:.6E}",
                "same_sign": s.same_sign,
            }
            for s in e.sensitivity
        ],
        "report_hash": report.report_hash,
        "claim": report.claim,
    }


def _eh03_sufficiency(path: Path, protocol_span: timedelta) -> dict[str, object]:
    connection = sqlite3.connect(path)
    rows = connection.execute(
        "select series, count(*), min(available_at), max(available_at) from futures_series_v1 "
        "where series in ('open_interest:5m', 'funding:applied:Regular', 'ohlcv:5m:final') "
        "group by series"
    ).fetchall()
    connection.close()
    spans = {name: {"rows": n, "first_available": a, "last_available": b} for name, n, a, b in rows}
    oi_rows = spans.get("open_interest:5m", {}).get("rows", 0)
    available = timedelta(minutes=5) * int(oi_rows)
    needed = EH03_MIN_DEVELOPMENT + EH03_MIN_HOLDOUT + timedelta(days=1) + timedelta(hours=6)
    return {
        "status": "not_assessable",
        "reason": "USD-M history is far shorter than a development plus holdout span and is "
        "research_only (ADR 0008); Binance exposes about 30 days of 5m open interest",
        "available_open_interest_span": str(available),
        "needed_span": str(needed),
        "protocol_span_used": str(protocol_span),
        "sources": spans,
        "unmeasured_outcomes": [
            "squeeze incidence (needs liquidations, collected only live)",
            "liquidity (needs book history)",
        ],
    }


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--db", type=Path, default=Path(".artifacts/phase5.1/spot.sqlite"))
    parser.add_argument(
        "--usdm", type=Path, default=Path(".artifacts/phase3.3/usdm-history.sqlite")
    )
    parser.add_argument(
        "--out", type=Path, default=Path(".artifacts/phase5.4/smoke-event-study.json")
    )
    args = parser.parse_args()
    started = time.monotonic()

    store = SQLiteCandleStore(args.db)
    raw = {symbol: _bars(store, symbol) for symbol in SYMBOLS}
    first = max(b[0].open_at for b in raw.values())
    last = min(b[-1].end_at for b in raw.values())
    first_day = (first + timedelta(days=1)).replace(hour=0, minute=0, second=0, microsecond=0)
    last_day = last.replace(hour=0, minute=0, second=0, microsecond=0)
    span = last_day - first_day
    development_end = first_day + timedelta(days=int(span.days * DEV_SHARE))
    embargo = timedelta(days=1)
    windows = Windows(development_end, embargo, development_end + embargo, last_day)
    views = {
        symbol: SeriesView(symbol, [b for b in bars if first <= b.open_at < last], STEP)
        for symbol, bars in raw.items()
    }
    # The protocols are frozen *after* the data exist, so the freeze is a declared
    # retrospective one placed at the holdout start; the grade is exploratory by design.
    frozen_at = windows.holdout_start

    registry = official_registry()
    known = datetime(2026, 12, 8, tzinfo=UTC)
    scheduled = current_events(registry, first.date(), last.date(), known)
    nyse = {
        symbol: events_from_calendar(
            scheduled,
            key=symbol,
            exchange="XNYS",
            kind="phase_open",
            phase="core",
            exposure="nyse_open",
            retrospective=True,
        )
        for symbol in SYMBOLS
    }
    session_events: tuple[StudyEvent, ...] = tuple(e for events in nyse.values() for e in events)

    evidence = {
        symbol: _candle_evidence(raw[symbol], symbol, first_day, last_day) for symbol in SYMBOLS
    }
    evidence_counts = Counter(
        f"{e.method}:{e.state}"
        for items in evidence.values()
        for e in items
        if e.quality == "valid"
    )

    def key_of(item: MarketEvidence) -> str:
        return item.instrument

    gap_events: list[StudyEvent] = []
    hunt_events: list[StudyEvent] = []
    for symbol in SYMBOLS:
        gap_events += events_from_evidence(
            evidence[symbol],
            method="smc-fair-value-gap",
            states={"bullish_fvg_open": 1, "bearish_fvg_open": -1},
            exposure="fair_value_gap",
            key_of=key_of,
        )
        hunt_events += events_from_evidence(
            evidence[symbol],
            method="stop-hunt-candidate",
            states={"stop_hunt_down_candidate": 1, "stop_hunt_up_candidate": -1},
            exposure="stop_hunt_candidate",
            key_of=key_of,
        )

    universe = SYMBOLS
    families: list[tuple[tuple[HypothesisProtocol, ...], tuple[StudyEvent, ...]]] = [
        (session_protocols(universe, windows), session_events),
        (eh05_protocols(universe, windows), tuple(gap_events + hunt_events)),
    ]
    estimates = []
    for protocols, events in families:
        for protocol in protocols:
            data = StudyData(views, events, "reconstructed", False, retrospective=True)
            estimates.append(estimate(freeze(protocol, frozen_at), data))
    # Each family is corrected over its declared members.
    reports = conclude(estimates, datetime.now(UTC))
    repeat = conclude(
        [
            estimate(
                e.frozen,
                StudyData(
                    views,
                    session_events
                    if e.frozen.protocol.hypothesis_id == "SES-01"
                    else tuple(gap_events + hunt_events),
                    "reconstructed",
                    False,
                    retrospective=True,
                ),
            )
            for e in estimates
        ],
        datetime.now(UTC),
    )
    reproduced = [a.estimate == b.estimate for a, b in zip(reports, repeat, strict=True)]

    eh03 = eh03_protocols(universe, windows)
    output = {
        "scope": "research only; retrospective, reconstructed, exploratory; no causal claim",
        "source": str(args.db),
        "span": {
            "first_day": first_day.isoformat(),
            "last_day": last_day.isoformat(),
            "days": span.days,
        },
        "windows": {
            "development_end": windows.development_end.isoformat(),
            "holdout_start": windows.holdout_start.isoformat(),
            "holdout_end": windows.holdout_end.isoformat(),
            "embargo": str(embargo),
            "frozen_at_declared": frozen_at.isoformat(),
        },
        "events": {
            "nyse_open": len(session_events),
            "nyse_open_per_symbol": {s: len(v) for s, v in nyse.items()},
            "fair_value_gap": len(gap_events),
            "stop_hunt_candidate": len(hunt_events),
            "valid_evidence_states": dict(sorted(evidence_counts.items())),
        },
        "reports": [_summary(r) for r in reports],
        "reproduced_identical": reproduced,
        "eh03": _eh03_sufficiency(args.usdm, EH03_MIN_DEVELOPMENT),
        "eh03_protocols": [p.protocol_id for p in eh03],
        "f8_extensions": [
            {"id": e.hypothesis_id, "status": e.status, "needs": list(e.needs)} for e in EXTENSIONS
        ],
        "elapsed_seconds": round(time.monotonic() - started, 1),
    }
    args.out.parent.mkdir(parents=True, exist_ok=True)
    args.out.write_text(json.dumps(output, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    print(json.dumps(output, indent=2, ensure_ascii=False))


if __name__ == "__main__":
    main()
