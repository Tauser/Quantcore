"""Collect and query public Binance Spot and USD-M market microstructure."""

import argparse
import asyncio
import json
import logging
import sqlite3
from dataclasses import asdict
from datetime import UTC, datetime, timedelta
from pathlib import Path
from time import monotonic

from pydantic import TypeAdapter

from quantcore.domain.microstructure import AggregateTrade, BookState, MicroInstrument, Trade
from quantcore.domain.ohlcv import CandleKey, UTCTimestamp
from quantcore.market_data.binance import BinanceError, BinanceSpotClient
from quantcore.market_data.binance_futures import BinanceFuturesClient
from quantcore.market_data.binance_micro import BinanceMicroRest
from quantcore.market_data.clock import ClockMonitor, ClockOptions
from quantcore.market_data.micro_collect import MicroCollector, MicroOptions
from quantcore.market_data.micro_sqlite import SQLiteMicroStore
from quantcore.market_data.sqlite import CandleEvidence, CandleStoreError, SQLiteCandleStore
from quantcore.market_data.streaming import _storage_call
from quantcore.settings import Settings

_LOG = logging.getLogger("quantcore.market_data.microstructure")
_TIMESTAMP = TypeAdapter(UTCTimestamp)
_MARKETS = ("spot", "usd-m-futures")
_KINDS = ("trade", "aggregate_trade", "book_snapshot", "book_delta", "book_state")


def _positive(value: str) -> int:
    count = int(value)
    if not 1 <= count <= 86_400_000:
        raise argparse.ArgumentTypeError("expected a positive integer at most 86400000")
    return count


def _timestamp(value: str) -> datetime:
    return _TIMESTAMP.validate_python(value)


async def _collect(args: argparse.Namespace) -> int:
    settings = Settings.from_env()
    clock = ClockMonitor(ClockOptions(), lambda: datetime.now(UTC), monotonic)
    store = await _storage_call(SQLiteMicroStore, args.db)
    client = (
        BinanceSpotClient(settings.binance, _LOG)
        if args.market == "spot"
        else BinanceFuturesClient(settings.binance, _LOG)
    )
    instruments = []
    async with client:
        if isinstance(client, BinanceSpotClient):
            for symbol in dict.fromkeys(value.strip().upper() for value in args.symbol):
                item = await client.resolve_symbol(symbol)
                instruments.append(
                    MicroInstrument(
                        market="spot",
                        symbol=item.source_symbol,
                        base_asset=item.base_asset,
                        quote_asset=item.quote_asset,
                    )
                )
        else:
            catalog = {row.instrument.symbol: row.instrument for row in await client.catalog(clock)}
            for symbol in dict.fromkeys(value.strip().upper() for value in args.symbol):
                item_futures = catalog.get(symbol)
                if item_futures is None:
                    raise ValueError(
                        f"symbol absent from Binance USD-M perpetual catalog: {symbol}"
                    )
                instruments.append(
                    MicroInstrument(
                        market="usd-m-futures",
                        symbol=item_futures.symbol,
                        base_asset=item_futures.base_asset,
                        quote_asset=item_futures.quote_asset,
                    )
                )
        collector = MicroCollector(
            BinanceMicroRest(client, clock),
            store,
            instruments,
            _LOG,
            options=MicroOptions(
                depth=args.depth,
                queue_size=args.queue_size,
                book_snapshot_seconds=args.snapshot_seconds,
                futures_trade_seconds=args.futures_trade_seconds,
                trade_repair_seconds=args.trade_repair_seconds,
                metrics_seconds=args.metrics_seconds,
            ),
        )
        stop = asyncio.Event()
        worker = asyncio.create_task(collector.run(stop))
        timer = (
            asyncio.get_running_loop().call_later(args.seconds, stop.set)
            if args.seconds is not None
            else None
        )
        try:
            report = await asyncio.shield(worker)
        except asyncio.CancelledError:
            stop.set()
            await worker
            raise
        finally:
            if timer is not None:
                timer.cancel()
        print(
            json.dumps({name: asdict(metrics) for name, metrics in report.items()}, sort_keys=True)
        )
        return 0 if any(item.frames or item.rest_received for item in report.values()) else 1


def _read(args: argparse.Namespace) -> int:
    if not args.db.is_file():
        raise ValueError("database file does not exist")
    if args.command == "audit-spot-candles":
        candle_store = SQLiteCandleStore(args.db)
        series = (
            "binance",
            "spot",
            CandleKey.normalize_symbol(args.symbol),
            CandleKey.normalize_timeframe(args.timeframe),
        )
        entries: tuple[tuple[int | None, CandleEvidence], ...]
        if args.archive_after is not None:
            if args.after is not None or args.as_of is not None:
                raise ValueError("archive pagination requires only the numeric revision cursor")
            entries = candle_store.archived_candle_evidence(
                series, after=args.archive_after, limit=args.limit
            )
        else:
            entries = tuple(
                (None, row)
                for row in candle_store.candle_evidence(
                    series, after=args.after, limit=args.limit, as_of=args.as_of
                )
            )
        for cursor, (candle, committed, quality) in entries:
            print(
                json.dumps(
                    {
                        "observation": candle.model_dump(mode="json"),
                        "committed_at": committed.isoformat() if committed else None,
                        "quality": quality,
                        "archive_cursor": cursor,
                    }
                )
            )
        return 0
    store = SQLiteMicroStore(args.db)
    store.initialize_micro()
    if args.command == "book-status":
        state = store.current_book(
            args.market, args.symbol, datetime.now(UTC), timedelta(seconds=args.max_age)
        )
        result = state.model_dump(mode="json") if state is not None else {"state": "unavailable"}
        if state is not None and state.best is not None:
            result["spread"] = str(state.best.spread)
        print(json.dumps(result))
        return 0
    for identifier, row in store.read_micro(
        args.market,
        args.symbol,
        kind=args.kind,
        after=args.after,
        limit=args.limit,
        as_of=args.as_of,
        start=args.start,
        end=args.end,
    ):
        result = {"cursor": identifier, **row.model_dump(mode="json")}
        if isinstance(row.data, (Trade, AggregateTrade)):
            result["aggressor_side"] = row.data.aggressor_side
        if isinstance(row.data, BookState) and row.data.best is not None:
            result["spread"] = str(row.data.best.spread)
        print(json.dumps(result))
    return 0


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="command", required=True)
    collect = commands.add_parser("collect")
    read = commands.add_parser("read")
    audit = commands.add_parser("audit-spot-candles")
    status = commands.add_parser("book-status")
    for command in (collect, read, audit, status):
        command.add_argument("--db", type=Path, required=True)
        command.add_argument(
            "--symbol", required=True, action="append" if command is collect else "store"
        )
    for command in (collect, read, status):
        command.add_argument("--market", choices=_MARKETS, required=True)
    for command in (read, audit):
        command.add_argument("--as-of", type=_timestamp)
        command.add_argument("--limit", type=_positive, default=1000)
    collect.add_argument("--seconds", type=_positive)
    collect.add_argument("--depth", type=_positive, default=1000)
    collect.add_argument("--queue-size", type=_positive, default=4096)
    collect.add_argument("--snapshot-seconds", type=_positive, default=300)
    collect.add_argument("--futures-trade-seconds", type=_positive, default=2)
    collect.add_argument("--trade-repair-seconds", type=_positive, default=15)
    collect.add_argument("--metrics-seconds", type=_positive, default=10)
    read.add_argument("--after", type=int, default=0)
    read.add_argument("--kind", choices=_KINDS)
    read.add_argument("--start", type=_timestamp, help="inclusive receipt time")
    read.add_argument("--end", type=_timestamp, help="exclusive receipt time")
    audit.add_argument("--after", type=_timestamp, help="exclusive candle-open cursor")
    audit.add_argument(
        "--archive-after", type=int, help="archived final revision cursor, starts at 0"
    )
    audit.add_argument("--timeframe", default="1m")
    status.add_argument("--max-age", type=_positive, default=15)
    args = parser.parse_args()
    logging.basicConfig(level=logging.INFO, format="%(levelname)s %(message)s")
    logging.getLogger("httpx").setLevel(logging.WARNING)
    try:
        return asyncio.run(_collect(args)) if args.command == "collect" else _read(args)
    except KeyboardInterrupt:
        return 130
    except (
        BinanceError,
        CandleStoreError,
        OSError,
        ValueError,
        sqlite3.Error,
        ExceptionGroup,
    ) as exc:
        _LOG.error("microstructure_failed: %s", exc)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
