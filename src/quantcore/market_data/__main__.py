"""Local entry point for public Spot symbols and OHLCV backfill."""

import argparse
import asyncio
import json
import sqlite3
from dataclasses import asdict
from datetime import datetime
from pathlib import Path

from pydantic import TypeAdapter, ValidationError

from quantcore.domain.ohlcv import UTCTimestamp
from quantcore.logging import create_logger
from quantcore.market_data.binance import BinanceError, BinanceSpotClient
from quantcore.market_data.ingestion import collect_candles
from quantcore.market_data.sqlite import CandleStoreError, SQLiteCandleStore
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
    args = parser.parse_args()
    try:
        settings = Settings.from_env()
        asyncio.run(_run(args, settings))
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
