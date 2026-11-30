"""Audit durable trade coverage and reconstruct qualified books from a local snapshot."""

import argparse
import json
import sqlite3
from collections.abc import Iterator
from contextlib import closing
from datetime import UTC, datetime
from itertools import pairwise
from pathlib import Path
from tempfile import TemporaryDirectory
from typing import Literal

from pydantic import TypeAdapter

from quantcore.domain.microstructure import (
    AggregateTrade,
    BookDelta,
    BookSnapshot,
    BookState,
    Market,
    MicroObservation,
    Trade,
    TradeKind,
)
from quantcore.domain.ohlcv import UTCTimestamp
from quantcore.market_data.micro_sqlite import SQLiteMicroStore, trade_id
from quantcore.market_data.order_book import BookInvalid, LocalBook

type Kind = Literal["trade", "aggregate_trade", "book_snapshot", "book_delta", "book_state"]


def observations_at(
    store: SQLiteMicroStore,
    market: Market,
    symbol: str,
    cutoff: datetime,
    kind: Kind | None = None,
) -> Iterator[MicroObservation]:
    after = 0
    while rows := store.read_micro(
        market, symbol, as_of=cutoff, kind=kind, after=after, limit=1000
    ):
        for _, row in rows:
            yield row
        after = rows[-1][0]


def _trades(
    store: SQLiteMicroStore, market: Market, symbol: str, cutoff: datetime, kind: TradeKind
) -> dict[str, object]:
    identifiers = set()
    observed: list[datetime] = []
    qualified_rpi_metadata = 0
    for row in observations_at(store, market, symbol, cutoff, kind):
        trade = row.data
        if not isinstance(trade, (Trade, AggregateTrade)) or row.provenance.event_at is None:
            raise ValueError("trade feed returned an incompatible observation")
        identifiers.add(trade_id(trade))
        observed.append(row.provenance.event_at)
        qualified_rpi_metadata += (
            trade.is_rpi is not None
            if isinstance(trade, Trade)
            else trade.non_rpi_quantity is not None
        )
    others = sorted(identifiers)
    return {
        "qualified": len(observed),
        "unique_ids": len(identifiers),
        "missing_between_observed_ids": sum(right - left - 1 for left, right in pairwise(others)),
        "earliest_event": min(observed).isoformat() if observed else None,
        "latest_event": max(observed).isoformat() if observed else None,
        "with_rpi_metadata": qualified_rpi_metadata,
    }


def _books(
    store: SQLiteMicroStore, market: Market, symbol: str, cutoff: datetime
) -> dict[str, int]:
    books: dict[str, LocalBook] = {}
    expected: dict[str, BookState] = {}
    counts = dict.fromkeys(
        ("snapshots", "deltas", "verified_states", "unproven_states", "errors"), 0
    )
    for row in observations_at(store, market, symbol, cutoff):
        data = row.data
        if isinstance(data, (Trade, AggregateTrade)):
            continue
        generation = data.generation
        try:
            if isinstance(data, BookSnapshot):
                books[generation] = LocalBook(market, data)
                counts["snapshots"] += 1
            elif isinstance(data, BookDelta):
                book = books.get(generation)
                if book is None:
                    continue
                state = book.apply(data)
                if state is not None:
                    counts["deltas"] += 1
                    expected[generation] = state
            elif data.state == "synchronized":
                key = "verified_states" if expected.get(generation) == data else "unproven_states"
                counts[key] += 1
            else:
                books.pop(generation, None)
                expected.pop(generation, None)
        except BookInvalid:
            counts["errors"] += 1
            books.pop(generation, None)
            expected.pop(generation, None)
    return counts


def audit(path: Path, market: Market, symbols: list[str], cutoff: datetime) -> dict[str, object]:
    source = path.resolve()
    if not source.is_file():
        raise ValueError("audit database does not exist")
    with TemporaryDirectory() as work:
        target = Path(work) / "snapshot.sqlite"
        with (
            closing(sqlite3.connect(source.as_uri() + "?mode=ro", uri=True)) as db,
            closing(sqlite3.connect(target)) as copy,
        ):
            db.backup(copy)
            if copy.execute("PRAGMA integrity_check").fetchone() != ("ok",):
                raise ValueError("audit snapshot failed SQLite integrity check")
        store = SQLiteMicroStore(target)
        report = {}
        with closing(sqlite3.connect(target)) as connection:
            for symbol in symbols:
                trades = {}
                for kind in ("trade", "aggregate_trade"):
                    coverage = _trades(store, market, symbol, cutoff, kind)
                    physical = connection.execute(
                        "SELECT COUNT(*) FROM micro_events_v1 "
                        "WHERE market=? AND symbol=? AND kind=?",
                        (market, symbol, kind),
                    ).fetchone()[0]
                    conflicts = connection.execute(
                        "SELECT COUNT(*) FROM micro_trade_conflicts_v1 "
                        "WHERE market=? AND symbol=? AND kind=?",
                        (market, symbol, kind),
                    ).fetchone()[0]
                    trades[kind] = dict(
                        coverage, physical_rows=physical, physical_conflicts=conflicts
                    )
                report[symbol] = {
                    "trades": trades,
                    "book": _books(store, market, symbol, cutoff),
                }
    return {
        "market": market,
        "cutoff": cutoff.isoformat(),
        "sqlite_integrity": "ok",
        "series": report,
    }


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--db", type=Path, required=True)
    parser.add_argument("--market", choices=("spot", "usd-m-futures"), required=True)
    parser.add_argument("--symbol", action="append", required=True)
    parser.add_argument("--as-of")
    args = parser.parse_args()
    cutoff = (
        TypeAdapter(UTCTimestamp).validate_python(args.as_of) if args.as_of else datetime.now(UTC)
    )
    print(json.dumps(audit(args.db, args.market, args.symbol, cutoff), sort_keys=True))


if __name__ == "__main__":
    main()
