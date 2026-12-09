"""07.2 soak: a configurable real-time paper run with restarts, resources and reconciliation.

Online and explicit; it never runs by itself and has no default duration beyond a few
minutes. It reads public closed candles in memory (nothing stored but each account's own
journal), runs a fleet (one isolated account per strategy, same candles and premises),
restarts the whole fleet every ``--restart-minutes`` (close, reopen from the journals,
refill the window from REST, catch up without deciding) and checks after every restart
that the accounts are unchanged and reconcile. At the end it writes, per strategy, the
monitoring report, the local alerts and the divergence against an ideal replay of the very
same candles. No order leaves the process; results are simulated and approve nothing.
"""

import argparse
import asyncio
import json
import sys
import tempfile
import time
from collections import Counter
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from pathlib import Path

from quantcore.logging import create_logger
from quantcore.market_data.binance import BinanceSpotClient, SpotInterval
from quantcore.market_data.operational import resident_memory_bytes
from quantcore.market_data.websocket import KlineStream
from quantcore.paper import live
from quantcore.paper.config import GuardPolicy, PaperConfig
from quantcore.paper.engine import PaperEngine
from quantcore.paper.fleet import PaperFleet
from quantcore.paper.monitor import build_report, divergence, write_alerts
from quantcore.paper.store import PaperStore
from quantcore.performance.contracts import PerformanceSpec
from quantcore.quantitative.indicator_types import IndicatorBar
from quantcore.risk.contracts import InstrumentSpec, RiskPolicy
from quantcore.settings import Settings
from quantcore.strategy.catalog import CATALOG


def _spec(symbol: str) -> InstrumentSpec:
    return InstrumentSpec(
        venue="binance",
        market="spot",
        instrument=symbol,
        settlement="asset",
        tick_size=Decimal("0.0001"),
        lot_size=Decimal("0.0001"),
        min_quantity=Decimal("0.0001"),
        min_notional=Decimal(5),
        source="declared-simulation-premise",
    )


async def main(args: argparse.Namespace) -> int:
    settings = Settings.from_env()
    logger = create_logger(settings.log_level)
    interval = SpotInterval.parse(args.interval)
    step = timedelta(milliseconds=interval.duration_ms)
    out: Path = args.out
    out.mkdir(parents=True, exist_ok=True)
    directory = out / "accounts"
    if directory.exists() and not args.resume:
        for item in directory.glob("*"):
            item.unlink()
    started = time.monotonic()
    cpu0 = time.process_time()
    samples: list[dict[str, object]] = []
    restarts: list[dict[str, object]] = []
    fed: list[tuple[str, IndicatorBar, bool]] = []  # exactly what the accounts were given
    async with BinanceSpotClient(settings.binance, logger) as client:
        symbols = [await client.resolve_symbol(item) for item in args.symbols]
        streams = [KlineStream(symbol, interval) for symbol in symbols]
        names = [s.canonical_symbol or s.source_symbol for s in symbols]
        config = PaperConfig(
            account_id="soak-7.2",
            label="exploratory",
            capital=Decimal(10000),
            currency="USDT",
            started_at=datetime.now(UTC),
            timeframe=args.interval,
            step=step,
            instruments=tuple(_spec(n) for n in names),
            risk=RiskPolicy(require_book=False),
            guard=GuardPolicy(
                stale_after=step * 2 + timedelta(seconds=30),
                max_decision_age=min(timedelta(minutes=2), step - timedelta(seconds=1)),
                reconcile_every=5,
            ),
            entry="limit",
        )

        async def warm() -> dict[str, list[IndicatorBar]]:
            now = datetime.now(UTC)
            return {
                live.series_key(s): await live.fetch_recent(client, s.symbol, interval, 120, now)
                for s in streams
            }

        async def backfill(stream: KlineStream, start: datetime, stop: datetime):  # type: ignore[no-untyped-def]
            now = datetime.now(UTC)
            page = await client.kline_page(
                stream.symbol,
                interval,
                start_ms=int(start.timestamp() * 1000),
                stop_ms=int(stop.timestamp() * 1000),
                limit=1000,
                as_of=now,
            )
            return live.bars_from_candles(page.candles, now)

        def open_fleet() -> PaperFleet:
            return PaperFleet(config, [cls() for cls in CATALOG], directory)

        remaining = args.minutes
        statuses: Counter[str] = Counter()
        ingest_ms: list[float] = []
        fleet = open_fleet()
        history = await warm()
        fleet.catch_up(history)
        initial = {k: list(v) for k, v in history.items()}
        while remaining > 0:
            segment = min(remaining, args.restart_minutes) if args.restart_minutes else remaining
            feed = live.LiveKlineFeed(streams, backfill=backfill)
            for key, bars in history.items():
                if bars:
                    feed.seed_last(key, bars[-1].open_at)

            def remember(event: live.FeedEvent, _status: str) -> None:
                if isinstance(event, live.Candle):
                    fed.append((event.key, event.bar, not event.backfill))

            stats = await live.run(
                fleet, feed, asyncio.Event(), limit=timedelta(minutes=segment), on_event=remember
            )
            statuses.update(stats.statuses)
            ingest_ms.extend(stats.ingest_ms)
            remaining -= segment
            before = {
                n: (s["ledger_fingerprint"], s["simulator_fingerprint"])
                for n, s in fleet.status().items()
            }
            check = fleet.reconcile()
            samples.append(
                {
                    "t_min": round((time.monotonic() - started) / 60, 2),
                    "rss_bytes": resident_memory_bytes(),
                    "cpu_s": round(time.process_time() - cpu0, 2),
                    "journal_bytes": sum(p.stat().st_size for p in directory.glob("*.sqlite3")),
                    "reconciled": all(r["ok"] for r in check.values()),
                }
            )
            if remaining > 0 and args.restart_minutes:
                fleet.close()
                fleet = open_fleet()
                history = await warm()
                last = {
                    k: datetime.fromisoformat(v)
                    for k, v in next(iter(fleet.status().values()))["last_open"].items()
                }  # type: ignore[attr-defined]
                fed.extend(
                    (k, b, False)
                    for k, bs in history.items()
                    for b in bs
                    if k in last and b.open_at > last[k]
                )
                fleet.catch_up(history)
                after = {
                    n: (s["ledger_fingerprint"], s["simulator_fingerprint"])
                    for n, s in fleet.status().items()
                }
                restarts.append(
                    {
                        "at_min": samples[-1]["t_min"],
                        "unchanged": before == after,
                        "reconciled": all(r["ok"] for r in fleet.reconcile().values()),
                    }
                )
        final_status = fleet.status()
        spec = PerformanceSpec(period=step, min_returns=30, min_trades=30)
        reports = {}
        alert_file = out / "alerts.jsonl"
        for name, engine in fleet.engines.items():
            report = build_report(engine.store, engine.config, spec, engine.status())
            reports[name] = json.loads(report.model_dump_json())
            write_alerts(alert_file, report.alerts)
        # Divergence: an ideal replay of the very candles this process saw, per strategy.
        divergences = {}
        with tempfile.TemporaryDirectory() as scratch:
            for name, engine in fleet.engines.items():
                clock = [config.started_at]
                twin = PaperEngine(
                    engine.config,
                    PaperStore(Path(scratch) / f"{name}.sqlite3"),
                    [next(c() for c in CATALOG if c.definition.name == name)],
                    now=lambda clock=clock: clock[0],
                )
                twin.set_connected(True, "ideal replay")
                for key, bars in initial.items():
                    twin.seed(key, bars)
                for key, bar, decide in fed:
                    clock[0] = bar.available_at
                    twin.ingest(key, bar, decide=decide)
                divergences[name] = json.loads(
                    divergence(engine.store, twin.store).model_dump_json()
                )
                twin.close()
        ok_restarts = all(r["unchanged"] and r["reconciled"] for r in restarts)
        recon = fleet.reconcile()
        fleet.close()
    report_out = {
        "source": "binance_spot_public (in memory)",
        "label": "exploratory: no strategy is approved for paper",
        "minutes": args.minutes,
        "restart_minutes": args.restart_minutes,
        "restarts": restarts,
        "feed_statuses": dict(statuses),
        "ingest_ms_p50": sorted(ingest_ms)[len(ingest_ms) // 2] if ingest_ms else None,
        "ingest_ms_max": max(ingest_ms) if ingest_ms else None,
        "resource_samples": samples,
        "reconciled": {n: r["ok"] for n, r in recon.items()},
        "accounts": {
            n: {k: s[k] for k in ("equity", "positions", "units")} for n, s in final_status.items()
        },
        "reports": reports,
        "divergence_vs_ideal_replay": divergences,
        "wall_seconds": round(time.monotonic() - started, 1),
    }
    (out / "soak-paper.json").write_text(
        json.dumps(report_out, indent=2, ensure_ascii=False, default=str) + "\n", encoding="utf-8"
    )
    print(
        json.dumps({k: v for k, v in report_out.items() if k != "reports"}, indent=2, default=str)
    )
    return 0 if ok_restarts and all(r["ok"] for r in recon.values()) else 1


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--symbols", nargs="+", default=["BTCUSDT", "ETHUSDT"])
    parser.add_argument("--interval", default="1m")
    parser.add_argument("--minutes", type=float, default=8.0)
    parser.add_argument("--restart-minutes", type=float, default=3.0)
    parser.add_argument("--out", type=Path, default=Path(".artifacts/phase7.2"))
    parser.add_argument("--resume", action="store_true")
    sys.exit(asyncio.run(main(parser.parse_args())))
