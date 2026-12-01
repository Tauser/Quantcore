"""Synthetic fixtures for post-commit trade conflict receipts and legacy migration."""

import sqlite3
from contextlib import closing
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest

from quantcore.domain.microstructure import MicroObservation, TradeKind
from quantcore.market_data.micro_sqlite import SQLiteMicroStore

pytestmark = pytest.mark.synthetic
START = datetime(2026, 1, 1, tzinfo=UTC)


def at(seconds: int) -> datetime:
    return START + timedelta(seconds=seconds)


def observation(
    price: str, second: int, *, kind: TradeKind = "trade", healthy: bool = True
) -> MicroObservation:
    ids = (
        {"trade_id": 4}
        if kind == "trade"
        else {"aggregate_trade_id": 4, "first_trade_id": 10, "last_trade_id": 15}
    )
    return MicroObservation.model_validate(
        {
            "instrument": {
                "market": "spot",
                "symbol": "TESTUSD",
                "base_asset": "TEST",
                "quote_asset": "USD",
            },
            "data": {"kind": kind, "price": price, "quantity": "1", "buyer_is_maker": True} | ids,
            "provenance": {
                "resource": "synthetic",
                "coverage": "order_book_trades" if kind == "trade" else "aggregate",
                "transport": "rest",
                "event_at": START,
                "received_at": at(second),
                "processed_at": at(second),
                "precommit_at": at(second) if healthy else None,
                "quality": "qualified" if healthy else "clock_unqualified",
            },
        }
    )


def visible(store: SQLiteMicroStore, second: int, kind: TradeKind = "trade") -> bool:
    return bool(store.read_micro("spot", "TESTUSD", kind=kind, as_of=at(second)))


def conflict_rows(path: Path) -> list[tuple[int, str | None, str | None]]:
    with closing(sqlite3.connect(path)) as db:
        return db.execute(
            "SELECT legacy_quarantine, first_precommit_at, committed_at "
            "FROM micro_trade_conflicts_v1"
        ).fetchall()


@pytest.mark.parametrize("kind", ["trade", "aggregate_trade"])
def test_physical_conflict_is_only_visible_from_its_durable_receipt(
    tmp_path: Path, kind: TradeKind
) -> None:
    path = tmp_path / "micro.sqlite"
    store = SQLiteMicroStore(path)
    other = "aggregate_trade" if kind == "trade" else "trade"
    store.write_micro(
        [observation("3", 1, kind=kind), observation("3", 1, kind=other)], release=lambda: at(2)
    )
    assert not visible(store, 1, kind)
    assert visible(store, 2, kind)

    def after_first_commit() -> datetime:
        # Independent connection sees the conflict on disk before the release.
        assert conflict_rows(path) == [(0, at(10).isoformat(timespec="microseconds"), None)]
        assert visible(store, 12, kind)
        assert store.trade_conflict_status(
            "spot", "TESTUSD", kind, as_of=at(12)
        ).pending_at_read == (4,)
        return at(12)

    result = store.write_micro([observation("4", 10, kind=kind)], release=after_first_commit)
    assert result.conflicts == 1
    store = SQLiteMicroStore(path)
    assert visible(store, 2, kind) and visible(store, 11, kind)
    assert not visible(store, 12, kind) and not visible(store, 20, kind)
    assert store.trade_conflict_status("spot", "TESTUSD", kind, as_of=at(11)).effective == ()
    assert store.trade_conflict_status("spot", "TESTUSD", kind, as_of=at(12)).effective == (4,)
    assert visible(store, 20, other)
    assert len(store.read_micro("spot", "TESTUSD", kind=kind)) == 1


@pytest.mark.parametrize("interrupted", [False, True])
def test_retry_requires_post_commit_clock_after_original_and_retry(
    tmp_path: Path, interrupted: bool
) -> None:
    path = tmp_path / "micro.sqlite"
    store = SQLiteMicroStore(path)
    store.write_micro([observation("3", 1)], release=lambda: at(2))

    def crash() -> datetime:
        raise RuntimeError("synthetic failure after first commit")

    if interrupted:
        with pytest.raises(RuntimeError, match="after first commit"):
            store.write_micro([observation("4", 12)], release=crash)
    else:
        store.write_micro([observation("4", 12)], release=lambda: None)
    reopened = SQLiteMicroStore(path)
    assert visible(reopened, 100)
    # Same trade even when Decimal encoding changes. Neither precommit can be bypassed.
    reopened.write_micro([observation("4.0", 5)], release=lambda: at(9))
    reopened.write_micro([observation("4.00", 14)], release=lambda: at(13))
    reopened.write_micro([observation("3", 14)], release=lambda: at(15))
    assert visible(reopened, 100)
    reopened.write_micro([observation("4", 20)], release=lambda: at(21))
    reopened.write_micro([observation("4.00", 10)], release=lambda: at(11))
    assert visible(reopened, 20)
    assert not visible(reopened, 21)
    assert conflict_rows(path) == [
        (0, at(12).isoformat(timespec="microseconds"), at(21).isoformat(timespec="microseconds"))
    ]


def test_original_unqualified_conflict_has_no_invented_receipt(tmp_path: Path) -> None:
    path = tmp_path / "micro.sqlite"
    store = SQLiteMicroStore(path)
    store.write_micro([observation("3", 1)], release=lambda: at(2))
    store.write_micro([observation("4", 8, healthy=False)], release=lambda: at(10))
    assert conflict_rows(path) == [(0, None, None)]
    assert visible(store, 10)
    store.write_micro([observation("4", 15)], release=lambda: at(20))
    assert set(conflict_rows(path)) == {
        (0, None, None),
        (0, at(15).isoformat(timespec="microseconds"), at(20).isoformat(timespec="microseconds")),
    }
    assert visible(store, 19)
    assert not visible(store, 20)


@pytest.mark.parametrize(
    ("kind", "key", "known", "contradictory"),
    [("trade", "is_rpi", True, False), ("aggregate_trade", "non_rpi_quantity", "1", "0")],
)
def test_enrichment_keeps_its_own_receipt_and_later_conflict(
    tmp_path: Path, kind: TradeKind, key: str, known, contradictory
) -> None:
    path = tmp_path / "enrichment.sqlite"
    store = SQLiteMicroStore(path)
    baseline = observation("3", 1, kind=kind)

    def update(second: int, value) -> MicroObservation:
        received = observation("3", second, kind=kind)
        body = received.model_dump()
        body["data"][key] = value
        return MicroObservation.model_validate(body)

    enhanced = update(3, known)
    store.write_micro([baseline], release=lambda: at(2))
    assert store.write_micro([enhanced], release=lambda: None).inserted == 1
    reopened = SQLiteMicroStore(path)
    assert len(reopened.read_micro("spot", "TESTUSD", kind=kind, as_of=at(3))) == 1
    result = reopened.write_micro([update(4, known)], release=lambda: at(5))
    assert (result.inserted, result.duplicates, result.gaps) == (0, 1, 0)
    early = reopened.read_micro("spot", "TESTUSD", kind=kind, as_of=at(4))
    assert [getattr(row.data, key) for _, row in early] == [None]
    ready = reopened.read_micro("spot", "TESTUSD", kind=kind, as_of=at(5))
    assert [getattr(row.data, key) for _, row in ready] == [None, getattr(enhanced.data, key)]
    assert ready[-1][1].provenance.committed_at == at(5)
    conflict = reopened.write_micro([update(6, contradictory)], release=lambda: at(7))
    assert conflict.conflicts == 1
    assert reopened.read_micro("spot", "TESTUSD", kind=kind, as_of=at(6)) == ready
    assert not visible(reopened, 7, kind)
    assert len(reopened.read_micro("spot", "TESTUSD", kind=kind)) == 2


def test_nested_writer_does_not_certify_another_pending_divergence(tmp_path: Path) -> None:
    path = tmp_path / "micro.sqlite"
    store = SQLiteMicroStore(path)
    store.write_micro([observation("3", 1)], release=lambda: at(2))

    def other_writer() -> None:
        SQLiteMicroStore(path).write_micro([observation("5", 13)], release=lambda: at(14))
        return None

    store.write_micro([observation("4", 10)], release=other_writer)
    assert visible(store, 13)
    assert not visible(store, 14)
    assert set(conflict_rows(path)) == {
        (0, at(10).isoformat(timespec="microseconds"), None),
        (0, at(13).isoformat(timespec="microseconds"), at(14).isoformat(timespec="microseconds")),
    }


def test_v3_legacy_conflict_stays_quarantined_at_every_cutoff_and_after_replay(
    tmp_path: Path,
) -> None:
    path = tmp_path / "legacy.sqlite"
    store = SQLiteMicroStore(path)
    store.write_micro([observation("3", 1)], release=lambda: at(2))
    with closing(sqlite3.connect(path)) as db, db:
        db.execute("DROP TABLE micro_trade_conflicts_v1")
        db.execute("""
            CREATE TABLE micro_trade_conflicts_v1 (
                market TEXT NOT NULL, symbol TEXT NOT NULL, kind TEXT NOT NULL,
                event_key TEXT NOT NULL, digest TEXT NOT NULL, observation TEXT NOT NULL,
                PRIMARY KEY(market, symbol, kind, event_key, digest)
            ) WITHOUT ROWID
        """)
        db.execute(
            "INSERT INTO micro_trade_conflicts_v1 VALUES ('spot','TESTUSD','trade','4','old',?)",
            (observation("4", 30).model_dump_json(),),
        )

    migrated = SQLiteMicroStore(path)
    assert not visible(migrated, 2) and not visible(migrated, 100)
    assert migrated.trade_conflict_status("spot", "TESTUSD", "trade", as_of=at(2)).legacy == (4,)
    migrated.write_micro([observation("4.00", 40)], release=lambda: at(50))
    migrated.initialize_micro()
    assert conflict_rows(path) == [(1, None, None)]
    assert not visible(migrated, 2) and not visible(migrated, 100)
    assert len(migrated.read_micro("spot", "TESTUSD")) == 1
    with closing(sqlite3.connect(path)) as db:
        assert db.execute("PRAGMA integrity_check").fetchone() == ("ok",)
        assert db.execute("PRAGMA user_version").fetchone() == (3,)
