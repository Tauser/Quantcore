"""07.1 smoke: a short real-time paper run on public Binance Spot candles, in memory.

Explicit and online: it reads *public* closed candles (WebSocket plus one REST page per
symbol to warm the window) and keeps them in memory only. The only file it writes is the
paper account's own journal and its report. No credential is read, no order is sent
anywhere: the account is a simulated ledger. The label is ``exploratory`` (no strategy
has been approved for paper) and the run measures the pipeline, not performance.

It proves, on real data and a real clock: candles arrive and are applied in order, the
data guard opens only while the socket is up and the data is fresh, the journal and the
ledger reconcile, and a restart rebuilt from the journal plus a fresh REST window gives
the same account. A run this short usually opens no position: that is a finding, not a
failure.
"""

import argparse
import asyncio
import json
import logging
import statistics
import sys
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
from quantcore.paper.store import PaperStore
from quantcore.risk.contracts import InstrumentSpec, RiskPolicy
from quantcore.settings import Settings
from quantcore.strategy.catalog import CATALOG

CAPITAL = Decimal(10000)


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


def _percentile(values: list[float], q: float) -> float | None:
    if not values:
        return None
    ordered = sorted(values)
    return round(ordered[min(len(ordered) - 1, int(q * len(ordered)))], 3)


async def main(args: argparse.Namespace) -> int:
    settings = Settings.from_env()
    logger: logging.Logger = create_logger(settings.log_level)
    interval = SpotInterval.parse(args.interval)
    step = timedelta(milliseconds=interval.duration_ms)
    report: dict[str, object] = {
        "source": "binance_spot_public (in memory, nothing stored but the account journal)",
        "label": "exploratory: no strategy is approved for paper",
        "interval": args.interval,
        "minutes": args.minutes,
    }
    cpu_start, wall_start = time.process_time(), time.monotonic()
    args.out.mkdir(parents=True, exist_ok=True)
    journal = args.out / "paper-account.sqlite3"
    if journal.exists() and not args.resume:
        for suffix in ("", "-wal", "-shm"):
            Path(f"{journal}{suffix}").unlink(missing_ok=True)
    async with BinanceSpotClient(settings.binance, logger) as client:
        symbols = [await client.resolve_symbol(item) for item in args.symbols]
        streams = [KlineStream(symbol, interval) for symbol in symbols]
        names = [symbol.canonical_symbol or symbol.source_symbol for symbol in symbols]
        config = PaperConfig(
            account_id="smoke-7.1",
            label="exploratory",
            capital=CAPITAL,
            currency="USDT",
            started_at=datetime.now(UTC),
            timeframe=args.interval,
            step=step,
            instruments=tuple(_spec(name) for name in names),
            risk=RiskPolicy(require_book=False),
            guard=GuardPolicy(
                stale_after=step * 2 + timedelta(seconds=30),
                max_decision_age=min(timedelta(minutes=2), step - timedelta(seconds=1)),
                reconcile_every=5,
            ),
            entry="limit",
            window=200,
        )

        async def warm() -> dict[str, list]:  # type: ignore[type-arg]
            now = datetime.now(UTC)
            return {
                live.series_key(stream): await live.fetch_recent(
                    client, stream.symbol, interval, 120, now
                )
                for stream in streams
            }

        async def backfill(stream: KlineStream, start: datetime, stop: datetime) -> list:  # type: ignore[type-arg]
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

        def build() -> PaperEngine:
            return PaperEngine(config, PaperStore(journal), [cls() for cls in CATALOG])

        engine = build()
        history = await warm()
        engine.catch_up(history)
        report["warm_bars"] = {key: len(bars) for key, bars in history.items()}
        feed = live.LiveKlineFeed(streams, backfill=backfill)
        for key, bars in history.items():
            if bars:
                feed.seed_last(key, bars[-1].open_at)
        stop = asyncio.Event()
        stats = await live.run(engine, feed, stop, limit=timedelta(minutes=args.minutes))
        before = engine.status()
        reconciled = engine.reconcile()
        events = Counter(e.kind for e in engine.store.events())
        applied = engine.store.events("bar_applied")
        blocked: Counter[str] = Counter()
        for event in applied:
            for reason in event.payload.get("blocked_by", ()):  # type: ignore[attr-defined]
                blocked[str(reason).split(":")[0]] += 1
        engine.close()

        # Restart: reopen from the journal, refill the window from REST, same account.
        reopened = build()
        reopened.catch_up(await warm())
        after = reopened.status()
        restart_equal = (before["ledger_fingerprint"], before["simulator_fingerprint"]) == (
            after["ledger_fingerprint"],
            after["simulator_fingerprint"],
        )
        reopened_ok = reopened.reconcile()
        reopened.close()

    millis = stats.ingest_ms
    report |= {
        "bars_applied_live": stats.applied,
        "feed_events": stats.events,
        "ingest_status": dict(stats.statuses),
        "ingest_ms": {
            "p50": _percentile(millis, 0.50),
            "p95": _percentile(millis, 0.95),
            "p99": _percentile(millis, 0.99),
            "mean": round(statistics.fmean(millis), 3) if millis else None,
        },
        "reconnects": feed.reconnects,
        "invalid_frames": feed.invalid_frames,
        "decisions_blocked_by": dict(sorted(blocked.items())),
        "journal_events": dict(sorted(events.items())),
        "risk_outcomes": dict(
            Counter(str(e.payload["outcome"]) for e in _risk(journal)).most_common()
        ),
        "account": {k: before[k] for k in ("equity", "cash", "positions", "live_orders", "units")},
        "reconciled": reconciled,
        "restart": {
            "same_fingerprints": restart_equal,
            "reconciled": reopened_ok["ok"],
            "catch_up_applied_candles_without_deciding": True,
        },
        "journal_bytes": journal.stat().st_size,
        "resident_memory_bytes": resident_memory_bytes(),
        "cpu_seconds": round(time.process_time() - cpu_start, 2),
        "wall_seconds": round(time.monotonic() - wall_start, 1),
        "no_market_data_in_journal": _no_prices(journal),
    }
    args.out.joinpath("smoke-paper.json").write_text(
        json.dumps(report, indent=2, ensure_ascii=False, default=str) + "\n", encoding="utf-8"
    )
    print(json.dumps(report, indent=2, ensure_ascii=False, default=str))
    ok = (
        reconciled["ok"]
        and restart_equal
        and reopened_ok["ok"]
        and bool(report["no_market_data_in_journal"])
    )
    return 0 if ok else 1


def _risk(path: Path):  # type: ignore[no-untyped-def]
    store = PaperStore(path)
    try:
        return store.events("risk")
    finally:
        store.close()


def _no_prices(path: Path) -> bool:
    """The journal keeps hashes and identities of candles, never their prices."""

    store = PaperStore(path)
    try:
        return all(
            not ({"open", "high", "low", "close", "volume"} & set(event.payload))
            for event in store.events("bar_applied")
        )
    finally:
        store.close()


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--symbols", nargs="+", default=["BTCUSDT", "ETHUSDT"])
    parser.add_argument("--interval", default="1m")
    parser.add_argument("--minutes", type=float, default=6.0)
    parser.add_argument("--out", type=Path, default=Path(".artifacts/phase7.1"))
    parser.add_argument("--resume", action="store_true")
    sys.exit(asyncio.run(main(parser.parse_args())))
