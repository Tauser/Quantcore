"""Verify premium and sampled liquidations against a bounded real USD-M collection."""

import argparse
import json
import sqlite3
from contextlib import closing
from datetime import UTC, datetime, timedelta
from decimal import Decimal, localcontext
from pathlib import Path

from quantcore.domain.futures import IndexPrice, Liquidation, MarkPrice
from quantcore.market_data.futures_sqlite import SQLiteFuturesStore
from quantcore.quantitative.contracts import Sample, SeriesId
from quantcore.quantitative.derivatives_basis import price_basis
from quantcore.quantitative.derivatives_liquidations import observed_liquidations


def run(path: Path) -> dict[str, object]:
    store = SQLiteFuturesStore(path)
    cutoff = datetime.now(UTC)
    with closing(sqlite3.connect(path)) as db:
        if db.execute("PRAGMA integrity_check").fetchone() != ("ok",):
            raise ValueError("SQLite integrity failure")
    results = {}
    for symbol in ("BTCUSDT", "ETHUSDT"):
        mark = store.audit_series_as_of(symbol, "mark_price", cutoff)
        index = store.audit_series_as_of(symbol, "index_price", cutoff)
        index_by_time = {row.event_at: row for row in index}
        matched = 0
        for row in mark:
            other = index_by_time.get(row.event_at)
            if (
                other is None
                or not isinstance(row.data, MarkPrice)
                or not isinstance(other.data, IndexPrice)
            ):
                continue
            assert row.event_at is not None and row.committed_at is not None
            assert other.event_at is not None and other.committed_at is not None
            label = dict(
                venue="binance",
                market="usd-m-futures",
                instrument=symbol,
                version="1",
                unit=row.instrument.quote_asset,
            )
            first = SeriesId(**label, source=row.resource, dataset="mark")
            second = SeriesId(**label, source=other.resource, dataset="index")
            x = Sample(
                end_at=row.event_at,
                available_at=row.committed_at,
                value=row.data.price,
                reference=f"mark:{row.event_at.isoformat()}",
            )
            y = Sample(
                end_at=other.event_at,
                available_at=other.committed_at,
                value=other.data.price,
                reference=f"index:{other.event_at.isoformat()}",
            )
            result = price_basis(first, second, x, y, as_of=cutoff, tolerance=timedelta(0))
            with localcontext() as ctx:
                ctx.prec = 80
                assert abs(
                    result.bps - 10000 * (row.data.price - other.data.price) / other.data.price
                ) < Decimal("1e-40")
            matched += 1
        liquidations = store.audit_series_as_of(symbol, "liquidation", cutoff)
        if liquidations:
            times = [row.event_at for row in liquidations if row.event_at is not None]
            summary = observed_liquidations(
                liquidations,
                start=min(times),
                end=max(times) + timedelta(microseconds=1),
                as_of=cutoff,
            )
            assert all(isinstance(row.data, Liquidation) for row in liquidations)
            assert summary.count == len(
                {(row.event_at, row.data.model_dump_json()) for row in liquidations}
            )
            distinct = {
                (row.event_at, row.data.model_dump_json()): row.data for row in liquidations
            }
            with localcontext() as ctx:
                ctx.prec = 80
                expected_base = sum(item.filled_base for item in distinct.values())
                expected_quote = sum(
                    item.filled_base * item.average_price for item in distinct.values()
                )
                assert summary.buy_executed_base is not None
                assert summary.sell_executed_base is not None
                assert summary.buy_executed_base + summary.sell_executed_base == expected_base
                assert summary.estimated_quote_notional == expected_quote
        results[symbol] = {
            "matched_mark_index": matched,
            "observed_liquidations": len(liquidations),
        }
        if not matched:
            raise ValueError("no matched mark/index observations")
    return {"cutoff": cutoff.isoformat(), "series": results, "sqlite_integrity": "ok"}


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--db", type=Path, required=True)
    print(json.dumps(run(parser.parse_args().db), sort_keys=True))


if __name__ == "__main__":
    main()
