"""SQLite invariants exercised with isolated synthetic OHLCV fixtures."""

import sqlite3
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest

from quantcore.domain.ohlcv import OHLCVCandle
from quantcore.market_data.sqlite import (
    CandleConflictError,
    CandleStoreError,
    SQLiteCandleStore,
    StoreWrite,
)

pytestmark = pytest.mark.synthetic

_START = datetime(2024, 1, 1, tzinfo=UTC)
_SYNTHETIC_PRICE = "1.000000000000000000000000000000000000001"


def _candle(
    minute: int = 0, *, final: bool = True, collected_seconds: int = 60, close: str = "1"
) -> OHLCVCandle:
    start = _START + timedelta(minutes=minute)
    return OHLCVCandle.model_validate(
        {
            "key": {
                "venue": "binance",
                "market": "spot",
                "symbol": "TEST/USD",
                "timeframe": "1m",
                "open_time": start,
            },
            "end_time": start + timedelta(minutes=1),
            "open": _SYNTHETIC_PRICE,
            "high": "2",
            "low": "0.1",
            "close": close,
            "volume": "9e-400",
            "is_final": final,
            "provenance": {
                "source_symbol": "TESTUSD",
                "resource": "/api/v3/klines",
                "transport": "rest",
                "collected_at": start + timedelta(seconds=collected_seconds),
            },
        }
    )


def _read(store: SQLiteCandleStore) -> tuple[OHLCVCandle, ...]:
    return store.read_series("binance", "spot", "TEST/USD", "1m")


def test_persistence_is_exact_ordered_and_idempotent_after_reopening(tmp_path: Path) -> None:
    path = tmp_path / "subdir" / "test.sqlite3"
    first, second = _candle(), _candle(1)
    store = SQLiteCandleStore(path)
    assert store.write_page([second, first]) == StoreWrite(inserted=2)
    store = SQLiteCandleStore(path)
    assert store.write_page([_candle(collected_seconds=65), second]) == StoreWrite(unchanged=2)
    assert _read(store) == (first, second)
    with closing(sqlite3.connect(path)) as db:
        storage_type, payload = db.execute(
            "SELECT typeof(observation), observation FROM candles ORDER BY open_time"
        ).fetchone()
    assert storage_type == "text"
    assert f'"open":"{_SYNTHETIC_PRICE}"' in payload


def test_partial_updates_are_monotonic_and_never_replace_a_final(tmp_path: Path) -> None:
    store = SQLiteCandleStore(tmp_path / "test.sqlite3")
    early = _candle(final=False, collected_seconds=10)
    late = _candle(final=False, collected_seconds=30, close="1.4")
    assert store.write_page([early, late, early]) == StoreWrite(1, 1, 1)
    assert _read(store) == (late,)
    with pytest.raises(CandleConflictError):
        store.write_page([_candle(final=False, collected_seconds=30, close="1.3")])
    final = _candle(close="1.7")
    late_partial = _candle(final=False, collected_seconds=90, close="1.2")
    assert store.write_page([final, late_partial]) == StoreWrite(updated=1, unchanged=1)
    assert _read(store) == (final,)


def test_conflicting_finals_abort_entire_page(tmp_path: Path) -> None:
    store = SQLiteCandleStore(tmp_path / "test.sqlite3")
    final = _candle()
    store.write_page([final])
    with pytest.raises(CandleConflictError):
        store.write_page([_candle(1), _candle(close="1.2")])
    assert _read(store) == (final,)


def test_concurrent_replays_share_a_single_logical_row(tmp_path: Path) -> None:
    path = tmp_path / "test.sqlite3"
    candle = _candle()

    def write(_: int) -> StoreWrite:
        return SQLiteCandleStore(path).write_page([candle])

    with ThreadPoolExecutor(max_workers=4) as pool:
        results = tuple(pool.map(write, range(8)))
    assert sum(item.inserted for item in results) == 1
    assert sum(item.unchanged for item in results) == 7
    assert _read(SQLiteCandleStore(path)) == (candle,)


def test_rejects_unknown_database_schema_version(tmp_path: Path) -> None:
    path = tmp_path / "test.sqlite3"
    with closing(sqlite3.connect(path)) as db:
        db.execute("PRAGMA user_version = 2")
    with pytest.raises(CandleStoreError, match="schema version"):
        SQLiteCandleStore(path)
