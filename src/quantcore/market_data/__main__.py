"""Local entry point for public Spot symbols and OHLCV backfill."""

import argparse
import asyncio
import json
import signal
import sqlite3
from dataclasses import asdict
from datetime import datetime
from math import isfinite
from pathlib import Path

from pydantic import TypeAdapter, ValidationError

from quantcore.domain.ohlcv import UTCTimestamp
from quantcore.logging import create_logger
from quantcore.market_data.binance import BinanceError, BinanceSpotClient, SpotInterval
from quantcore.market_data.clock import ClockOptions
from quantcore.market_data.ingestion import collect_candles
from quantcore.market_data.sqlite import CandleStoreError, SQLiteCandleStore
from quantcore.market_data.streaming import BinanceKlineCollector, StreamOptions
from quantcore.market_data.websocket import MAX_STREAMS, KlineStream
from quantcore.settings import Settings

_TIMESTAMP: TypeAdapter[datetime] = TypeAdapter(UTCTimestamp)


def _utc_argument(value: str) -> datetime:
    try:
        return _TIMESTAMP.validate_python(value)
    except ValidationError:
        raise argparse.ArgumentTypeError("expected ISO 8601 with a timezone") from None


async def _run(args: argparse.Namespace, settings: Settings) -> None:
    logger = create_logger(settings.log_level)
    async with BinanceSpotClient(settings.binance, logger) as client:
        if args.command == "symbols":
            symbols = await client.list_symbols()
            print(
                json.dumps(
                    [
                        {**symbol.model_dump(), "canonical_symbol": symbol.canonical_symbol}
                        for symbol in symbols
                    ]
                )
            )
            return

        store = await asyncio.to_thread(SQLiteCandleStore, args.database)
        if args.command == "stream":
            if args.duration is not None and (not isfinite(args.duration) or args.duration <= 0):
                raise ValueError("stream duration must be finite and positive")
            options = StreamOptions(
                reconnect_initial=args.reconnect_initial,
                reconnect_max=args.reconnect_max,
                queue_size=args.queue_size,
                frame_queue=args.frame_queue,
                queue_timeout=args.queue_timeout,
                receive_timeout=args.receive_timeout,
                supervision_interval=args.supervision_interval,
                rest_settle_seconds=args.rest_settle_seconds,
                initial_candles=args.initial_candles,
                series_silence=args.series_silence,
                clock=ClockOptions(
                    interval=args.clock_interval,
                    warn_offset_ms=args.clock_warn_offset_ms,
                    max_offset_ms=args.clock_max_offset_ms,
                    max_uncertainty_ms=args.clock_max_uncertainty_ms,
                    jump_ms=args.clock_jump_ms,
                    future_ms=args.clock_future_ms,
                ),
            )
            intervals = [SpotInterval.parse(value) for value in args.interval]
            if len(args.symbol) * len(intervals) > MAX_STREAMS:
                raise ValueError("configure at most 1024 Binance kline streams")
            instruments = [await client.resolve_symbol(value) for value in args.symbol]
            streams = [
                KlineStream(symbol, interval) for symbol in instruments for interval in intervals
            ]
            collector = BinanceKlineCollector(client, store, streams, logger, options)
            stop = asyncio.Event()
            loop = asyncio.get_running_loop()
            previous = signal.signal(
                signal.SIGTERM, lambda *_args: loop.call_soon_threadsafe(stop.set)
            )
            timer = loop.call_later(args.duration, stop.set) if args.duration is not None else None
            try:
                await collector.run(stop)
            finally:
                if timer is not None:
                    timer.cancel()
                signal.signal(signal.SIGTERM, previous)
            return
        result = await collect_candles(
            client,
            store,
            args.symbol,
            args.interval,
            args.start,
            args.end,
            page_size=args.page_size,
        )
        logger.info(
            "binance_collection_completed",
            extra={
                "fields": {
                    "pages": result.pages,
                    "candles": result.candles,
                    "gap_ranges": len(result.gaps),
                    "stale": result.stale,
                }
            },
        )
        print(json.dumps(asdict(result), default=datetime.isoformat))


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    subcommands = parser.add_subparsers(dest="command", required=True)
    subcommands.add_parser("symbols", help="list tradable Binance Spot symbols")
    backfill = subcommands.add_parser("backfill", help="collect Spot candles into SQLite")
    backfill.add_argument("symbol")
    backfill.add_argument("interval")
    backfill.add_argument("--start", type=_utc_argument, required=True)
    backfill.add_argument("--end", type=_utc_argument, required=True)
    backfill.add_argument("--page-size", type=int, default=1000)
    backfill.add_argument("--database", type=Path, default=Path("data/market.sqlite3"))
    stream = subcommands.add_parser("stream", help="continuously collect Binance Spot klines")
    stream.add_argument("--symbol", action="append", required=True)
    stream.add_argument("--interval", action="append", required=True)
    stream.add_argument("--database", type=Path, default=Path("data/market.sqlite3"))
    defaults = StreamOptions()
    stream.add_argument("--reconnect-initial", type=float, default=defaults.reconnect_initial)
    stream.add_argument("--reconnect-max", type=float, default=defaults.reconnect_max)
    stream.add_argument("--queue-size", type=int, default=defaults.queue_size)
    stream.add_argument("--frame-queue", type=int, default=defaults.frame_queue)
    stream.add_argument("--queue-timeout", type=float, default=defaults.queue_timeout)
    stream.add_argument("--receive-timeout", type=float, default=defaults.receive_timeout)
    stream.add_argument("--supervision-interval", type=float, default=defaults.supervision_interval)
    stream.add_argument("--rest-settle-seconds", type=float, default=defaults.rest_settle_seconds)
    stream.add_argument("--initial-candles", type=int, default=defaults.initial_candles)
    stream.add_argument("--series-silence", type=float, default=defaults.series_silence)
    stream.add_argument("--duration", type=float, help="stop gracefully after this many seconds")
    stream.add_argument("--clock-interval", type=float, default=defaults.clock.interval)
    stream.add_argument("--clock-warn-offset-ms", type=float, default=defaults.clock.warn_offset_ms)
    stream.add_argument("--clock-max-offset-ms", type=float, default=defaults.clock.max_offset_ms)
    stream.add_argument(
        "--clock-max-uncertainty-ms", type=float, default=defaults.clock.max_uncertainty_ms
    )
    stream.add_argument("--clock-jump-ms", type=float, default=defaults.clock.jump_ms)
    stream.add_argument("--clock-future-ms", type=float, default=defaults.clock.future_ms)
    args = parser.parse_args()
    try:
        settings = Settings.from_env()
        asyncio.run(_run(args, settings))
    except KeyboardInterrupt:
        return 130
    except (ValidationError, sqlite3.Error, OSError) as exc:
        create_logger("ERROR").error(
            "market_data_command_failed", extra={"fields": {"kind": type(exc).__name__}}
        )
        return 1
    except (BinanceError, CandleStoreError, ValueError) as exc:
        create_logger("ERROR").error(
            "market_data_command_failed",
            extra={"fields": {"kind": type(exc).__name__, "reason": str(exc)}},
        )
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
