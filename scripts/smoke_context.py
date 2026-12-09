"""08.5 smoke: contextual fusion and the EH-04 study on the data of the earlier increments.

Research only, offline (reads the local stores of 08.1-08.3 and the frozen candle backfill of
5.1; no network). It (1) runs the EH-04 protocol on the real BTC/ETH/SOL/BNB/XRP candles
around the payroll and CPI releases in the window (retrospective and reconstructed, so the
verdict is capped at inconclusive and a small sample is reported as such), (2) assesses BTC
with the contextual fusion and frozen weights, (3) writes the context report and the AI report
through the validator (offline provider, no model called). It claims no effect and no signal.
"""

import json
from datetime import UTC, datetime, time, timedelta
from pathlib import Path
from types import SimpleNamespace

from quantcore.ai.contracts import Pack, make_evidence
from quantcore.ai.report import generate
from quantcore.context.adapters import (
    chain_evidence,
    macro_evidence,
    market_evidence,
    news_evidence,
    upcoming_events,
)
from quantcore.context.fusion import DEFAULT_WEIGHTS, ContextAssessment, assess, freeze_weights
from quantcore.eventstudy.contracts import freeze
from quantcore.eventstudy.engine import StudyData, conclude, estimate
from quantcore.eventstudy.series import SeriesView
from quantcore.eventstudy.studies import EXTENSIONS, Windows, eh04_protocols, events_from_macro
from quantcore.macro.catalog import BY_ID
from quantcore.macro.pit import initial_releases
from quantcore.macro.store import MacroStore
from quantcore.market_data.sqlite import SQLiteCandleStore
from quantcore.news.catalog import SOURCES
from quantcore.news.classify import classify, verify
from quantcore.news.dedup import cluster
from quantcore.news.events import news_events
from quantcore.news.store import NewsStore
from quantcore.onchain.chain import ChainStore
from quantcore.quantitative.indicator_types import IndicatorBar

SYMBOLS = ("BNB/USDT", "BTC/USDT", "ETH/USDT", "SOL/USDT", "XRP/USDT")
STEP = timedelta(minutes=5)
DELAY = timedelta(seconds=2)


def bars(store: SQLiteCandleStore, symbol: str) -> list[IndicatorBar]:
    return [
        IndicatorBar(
            open_at=r.key.open_time,
            end_at=r.end_time,
            available_at=r.end_time + DELAY,
            open=r.open,
            high=r.high,
            low=r.low,
            close=r.close,
            base_volume=r.volume,
            reference=f"binance:{symbol}:5m:{r.key.open_time.isoformat()}",
        )
        for r in store.read_series("binance", "spot", symbol, "5m")
        if r.is_final
    ]


def eh04(macro: MacroStore, candles: Path) -> dict[str, object]:
    store = SQLiteCandleStore(candles)
    raw = {s: bars(store, s) for s in SYMBOLS}
    first = max(b[0].open_at for b in raw.values())
    last = min(b[-1].end_at for b in raw.values())
    first_day = (first + timedelta(days=1)).replace(hour=0, minute=0, second=0, microsecond=0)
    last_day = last.replace(hour=0, minute=0, second=0, microsecond=0)
    span = last_day - first_day
    development_end = first_day + timedelta(days=int(span.days * 0.6))
    windows = Windows(
        development_end, timedelta(days=1), development_end + timedelta(days=1), last_day
    )
    views = {
        s: SeriesView(s, [b for b in v if first <= b.open_at < last], STEP) for s, v in raw.items()
    }
    releases = []
    for dataset in ("payroll-total-nonfarm", "cpi-all-items"):
        series = BY_ID[dataset].series_id
        for reading in initial_releases(macro.vintages(series)):
            if first_day.date() <= reading.vintage <= last_day.date():
                releases.append(SimpleNamespace(series_id=series, vintage=reading.vintage))
    events = events_from_macro(
        releases,
        keys=SYMBOLS,
        exposure="macro_release",
        release_time=time(8, 30),
        zone="America/New_York",
    )
    (protocol,) = eh04_protocols(SYMBOLS, windows)
    frozen = freeze(protocol, windows.holdout_start)  # retrospective freeze, declared
    est = estimate(frozen, StudyData(views, events, "reconstructed", False, retrospective=True))
    (report,) = conclude([est], datetime.now(UTC))
    return {
        "span_days": span.days,
        "releases_in_window": sorted(f"{r.series_id}:{r.vintage}" for r in releases),
        "events": len(events),
        "verdict": json.loads(report.model_dump_json()).get("verdict"),
        "grade": "exploratory (retrospective, reconstructed, assumed release time 08:30 ET)",
        "note": "a small number of releases cannot support or refute; shown, not claimed",
    }


def context(macro: MacroStore, now: datetime) -> tuple[ContextAssessment, list[str]]:
    evidence, missing = macro_evidence(macro, now)
    absent = [f"macro:{m}" for m in missing]
    chain_path = Path("data/onchain/chain.sqlite3")
    if chain_path.exists():
        chain = ChainStore(chain_path)
        tip = chain.tip(now)
        if tip is not None:
            evidence += chain_evidence(tip[0], now)
        chain.close()
    news_path = Path("data/news/news.sqlite3")
    if news_path.exists():
        news = NewsStore(news_path)
        specs = {s.source_id: s for s in SOURCES}
        groups = cluster(news.as_of(now))
        info = {
            g.original.item_id: verify(classify(g.original, specs[g.original.source_id]), g, specs)
            for g in groups
        }
        added, aside = news_evidence(news_events(groups, info))
        evidence += added
        absent += [f"news:{a}" for a in aside[:3]]
        news.close()
    absent.append("market-fusion (v1 abstained on every real cut)")
    release_ids = {50: "employment", 10: "cpi"}
    upcoming = upcoming_events(macro, release_ids, now, timedelta(days=3))
    frozen = freeze_weights(DEFAULT_WEIGHTS, datetime(2026, 12, 9, tzinfo=UTC))
    assessment = assess(
        "BTC", now, timedelta(days=3), [*evidence, *market_evidence(None, now)], upcoming, frozen
    )
    return assessment, absent


def main() -> int:
    now = datetime.now(UTC)
    macro = MacroStore(Path("data/macro/macro.sqlite3"))
    out: dict[str, object] = {
        "as_of": now.isoformat(),
        "scope": "research only; no signal, no causal claim",
    }
    out["eh04"] = eh04(macro, Path(".artifacts/phase5.1/spot.sqlite"))
    assessment, absent = context(macro, now)
    out["context"] = json.loads(assessment.model_dump_json())  # type: ignore[attr-defined]
    out["extensions"] = {e.hypothesis_id: e.status for e in EXTENSIONS}
    reading: ContextAssessment = assessment  # type: ignore[assignment]
    evidence = [
        make_evidence(
            "estimate",
            "context:fusion-context/v1",
            "Contextual reading of BTC",
            f"reading {reading.reading}; "
            f"families covered {', '.join(reading.covered) or 'none'}; "
            f"event risk {reading.event_risk}",
            now,
            quality="declared conventions, unvalidated",
        )
    ]
    pack = Pack(
        as_of=now,
        evidence=tuple(evidence),
        absent=tuple(sorted(set(absent))),
    )
    generated = generate(pack, language="pt")
    out["ai_report"] = {
        "source": generated.source,
        "sections": [s.title for s in generated.report.sections],
        "violations": list(generated.violations),
    }
    path = Path(".artifacts/phase8.5/smoke-context.json")
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(out, indent=2, default=str) + "\n", encoding="utf-8")
    print(
        json.dumps({k: out[k] for k in ("eh04", "extensions", "ai_report")}, indent=2, default=str)
    )
    c = out["context"]
    print(
        json.dumps(
            {
                k: c[k]
                for k in (
                    "reading",
                    "score",
                    "covered",
                    "missing",
                    "event_risk",
                    "abstention",
                    "contradictions",
                )
            },
            default=str,
        )
    )  # type: ignore[index]
    macro.close()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
