"""09.3 soak: public Binance candles processed in memory only, with only a summary kept.

Product Owner rule (2026-12-10): market data is processed in memory and written nowhere,
not even in logs. So this runs the real pipeline (live feed, strategies, risk, simulated
execution) with the paper journal in an in-memory SQLite database, and writes one JSON file
with durations, counts, reconnects, errors and resource samples. No price, candle, order or
position appears in it or on the console.
"""

import argparse
import asyncio
import json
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


def _files(root: Path) -> set[str]:
    return {str(p.relative_to(root)) for p in root.rglob("*") if p.is_file()}


async def main(args: argparse.Namespace) -> int:
    settings = Settings.from_env()
    logger = create_logger("WARNING")  # warnings only: they carry kinds, never market data
    interval = SpotInterval.parse(args.interval)
    step = timedelta(milliseconds=interval.duration_ms)
    watched = Path("data")
    before_files = _files(watched) if watched.exists() else set()
    started = datetime.now(UTC)
    wall, cpu = time.monotonic(), time.process_time()
    errors: Counter[str] = Counter()
    statuses: Counter[str] = Counter()
    samples: list[dict[str, float | int | None]] = []
    latencies: list[float] = []
    async with BinanceSpotClient(settings.binance, logger) as client:
        symbols = [await client.resolve_symbol(item) for item in args.symbols]
        streams = [KlineStream(symbol, interval) for symbol in symbols]
        names = [s.canonical_symbol or s.source_symbol for s in symbols]
        config = PaperConfig(
            account_id="soak-memory",
            label="exploratory",
            capital=Decimal(10000),
            currency="USDT",
            started_at=started,
            timeframe=args.interval,
            step=step,
            instruments=tuple(_spec(n) for n in names),
            risk=RiskPolicy(require_book=False),
            guard=GuardPolicy(
                stale_after=step * 2 + timedelta(seconds=30),
                max_decision_age=min(timedelta(minutes=2), step - timedelta(seconds=1)),
                reconcile_every=10,
            ),
        )
        engine = PaperEngine(config, PaperStore(Path(":memory:")), [c() for c in CATALOG])

        async def backfill(stream: KlineStream, begin: datetime, end: datetime) -> list:  # type: ignore[type-arg]
            now = datetime.now(UTC)
            page = await client.kline_page(
                stream.symbol,
                interval,
                start_ms=int(begin.timestamp() * 1000),
                stop_ms=int(end.timestamp() * 1000),
                limit=1000,
                as_of=now,
            )
            return live.bars_from_candles(page.candles, now)

        feed = live.LiveKlineFeed(streams, backfill=backfill)
        for stream in streams:
            history = await live.fetch_recent(
                client, stream.symbol, interval, 200, datetime.now(UTC)
            )
            key = live.series_key(stream)
            engine.warm_up(key, history)
            if history:
                feed.seed_last(key, history[-1].open_at)
        stop = asyncio.Event()

        def on_event(event: live.FeedEvent, status: str) -> None:
            statuses[status if isinstance(event, live.Candle) else f"conn:{status}"] += 1
            if isinstance(event, live.Candle) and not event.backfill:
                latencies.append((event.bar.available_at - event.bar.end_at).total_seconds())

        async def sample() -> None:
            while not stop.is_set():
                samples.append(
                    {
                        "minute": round((time.monotonic() - wall) / 60, 1),
                        "rss_bytes": resident_memory_bytes(),
                        "cpu_seconds": round(time.process_time() - cpu, 2),
                    }
                )
                try:
                    await asyncio.wait_for(stop.wait(), 300)
                except TimeoutError:
                    continue

        sampler = asyncio.create_task(sample())
        try:
            stats = await live.run(
                engine, feed, stop, limit=timedelta(minutes=args.minutes), on_event=on_event
            )
            applied, ingest_ms = stats.applied, stats.ingest_ms
        except Exception as exc:  # the summary must say it failed, never what the data was
            errors[type(exc).__name__] += 1
            applied, ingest_ms = 0, []
        stop.set()
        await sampler
        reconciled = engine.reconcile()["ok"] if not errors else False
        status = engine.status()
        engine.close()

    def pct(values: list[float], q: float) -> float | None:
        ordered = sorted(values)
        return round(ordered[min(len(ordered) - 1, int(q * len(ordered)))], 3) if ordered else None

    after_files = _files(watched) if watched.exists() else set()
    expected = int(args.minutes * 60 / step.total_seconds()) * len(args.symbols)
    summary = {
        "kind": "soak_in_memory",
        "started_at": started.isoformat(),
        "duration_minutes": round((time.monotonic() - wall) / 60, 2),
        "symbols": len(args.symbols),
        "interval": args.interval,
        "candles_applied": applied,
        "candles_expected_about": expected,
        "event_status_counts": dict(statuses),
        "reconnects": feed.reconnects,
        "invalid_frames": feed.invalid_frames,
        "unobserved_bars": status["unobserved_bars"],
        "blocked_series": len(status["blocked_series"]),  # type: ignore[arg-type]
        "errors": dict(errors),
        "reconciled": reconciled,
        "receipt_lag_seconds": {"p50": pct(latencies, 0.5), "p95": pct(latencies, 0.95)},
        "ingest_ms": {
            "p50": pct(ingest_ms, 0.5),
            "p95": pct(ingest_ms, 0.95),
            "max": pct(ingest_ms, 1.0),
        },
        "resource_samples": samples,
        "cpu_seconds": round(time.process_time() - cpu, 2),
        "market_data_written": bool(after_files - before_files),
        "new_files_under_data": sorted(after_files - before_files),
    }
    args.out.parent.mkdir(parents=True, exist_ok=True)
    args.out.write_text(json.dumps(summary, indent=2) + "\n", encoding="utf-8")
    print(json.dumps({k: v for k, v in summary.items() if k != "resource_samples"}))
    return 0 if not errors and reconciled else 1


def run(args: argparse.Namespace) -> int:
    """Never print a traceback: an exception message could carry market data."""

    try:
        return asyncio.run(main(args))
    except BaseException as exc:
        args.out.parent.mkdir(parents=True, exist_ok=True)
        args.out.write_text(
            json.dumps({"kind": "soak_in_memory", "failed": type(exc).__name__}) + "\n",
            encoding="utf-8",
        )
        print(f"soak failed: {type(exc).__name__}")
        return 1


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument(
        "--symbols", nargs="+", default=["BTCUSDT", "ETHUSDT", "SOLUSDT", "BNBUSDT", "XRPUSDT"]
    )
    parser.add_argument("--interval", default="1m")
    parser.add_argument("--minutes", type=float, default=60.0)
    parser.add_argument("--out", type=Path, default=Path(".artifacts/phase9.3/soak-summary.json"))
    sys.exit(run(parser.parse_args()))
