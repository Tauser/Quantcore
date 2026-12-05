"""Synthetic publication race, rollback and immutable receipt checks."""

import json
import sqlite3
from collections.abc import Iterator
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from datetime import datetime, timedelta
from pathlib import Path
from threading import Event

import pytest
from test_futures_witness import _INSTRUMENT, _POPULATION, _START, _oi
from test_witnessed_liquidations import _row as _liquidation

from quantcore.domain.futures import FuturesObservation
from quantcore.market_data.futures_publication import (
    ConditionalFuturesPublicationBound,
    FuturesPublicationIntegrityError,
    FuturesPublicationReceipt,
    SQLiteFuturesPublicationStore,
)
from quantcore.market_data.futures_sqlite import FuturesUTCVisibilityError, SQLiteFuturesStore
from quantcore.market_data.futures_witness import _digest

pytestmark = pytest.mark.synthetic


def test_observation_follows_primary_commit_even_if_legacy_certificate_is_held(
    tmp_path: Path,
) -> None:
    source = SQLiteFuturesStore(tmp_path / "source.sqlite")
    publications = SQLiteFuturesPublicationStore(source)
    writing = Event()
    allow_commit = Event()
    committed = Event()
    publish_certificate = Event()
    first = _oi("1")

    def observations() -> Iterator[FuturesObservation]:
        yield first
        writing.set()
        assert allow_commit.wait(5)

    def release() -> datetime:
        committed.set()
        assert publish_certificate.wait(5)
        return _START

    with ThreadPoolExecutor(max_workers=1) as executor:
        pending = executor.submit(source.write_futures, observations(), release=release)
        try:
            assert writing.wait(5)
            assert publications.observe(now=lambda: _START) is None
            allow_commit.set()
            assert committed.wait(5)
            assert source.audit_series_as_of(_INSTRUMENT.symbol, _POPULATION, _START) == ()
            receipt = publications.observe(now=lambda: _START)
            assert receipt is not None
            assert tuple(entry.observation for entry in receipt.entries) == (first,)
        finally:
            allow_commit.set()
            publish_certificate.set()
        assert pending.result(timeout=5) == 1

    assert publications.replay(receipt) == receipt
    assert source.audit_series_as_of(_INSTRUMENT.symbol, _POPULATION, _START) != ()
    with pytest.raises(FuturesUTCVisibilityError):
        source.confirmable_as_of(_INSTRUMENT.symbol, _START)


def test_installation_excludes_legacy_and_retries_do_not_republish(tmp_path: Path) -> None:
    path = tmp_path / "source.sqlite"
    source = SQLiteFuturesStore(path)
    legacy, first, second = _oi("1"), _oi("2"), _liquidation(0)
    assert source.write_futures((legacy,), release=lambda: _START) == 1
    publications = SQLiteFuturesPublicationStore(source)
    assert publications.observe() is None
    assert source.write_futures((legacy, first, first, second), release=lambda: None) == 2
    page = publications.observe(limit=1, now=lambda: _START)
    assert page is not None and page.entries[0].observation == first
    later = publications.observe(after_sequence=page.entries[0].sequence, now=lambda: _START)
    assert later is not None and later.entries[0].observation == second
    assert [page.entries[0].sequence, later.entries[0].sequence] == [1, 2]
    assert publications.observe(after_sequence=2) is None
    assert source.write_futures((first, second), release=lambda: _START) == 0
    reopened = SQLiteFuturesPublicationStore(SQLiteFuturesStore(path))
    portable = FuturesPublicationReceipt.model_validate_json(page.model_dump_json())
    assert reopened.replay(portable) == page
    assert reopened.observe(after_sequence=2) is None


def test_rollback_discards_ledger_and_postcommit_failure_leaves_rows_observable(
    tmp_path: Path,
) -> None:
    source = SQLiteFuturesStore(tmp_path / "source.sqlite")
    publications = SQLiteFuturesPublicationStore(source)
    first = _oi("1")

    def broken_batch() -> Iterator[FuturesObservation]:
        yield first
        raise RuntimeError("insert failed")

    def broken_release() -> datetime:
        raise RuntimeError("certificate failed")

    with pytest.raises(RuntimeError, match="insert failed"):
        source.write_futures(broken_batch())
    assert publications.observe() is None
    with pytest.raises(RuntimeError, match="certificate failed"):
        source.write_futures((first,), release=broken_release)
    receipt = publications.observe(now=lambda: _START)
    assert receipt is not None and receipt.entries[0].sequence == 1
    assert receipt.entries[0].observation == first


def test_declaration_is_bound_to_receipt_and_never_authorizes_confirmation(tmp_path: Path) -> None:
    source = SQLiteFuturesStore(tmp_path / "source.sqlite")
    publications = SQLiteFuturesPublicationStore(source)
    source.write_futures((_oi("1"),), release=lambda: _START)
    receipt = publications.observe(now=lambda: _START)
    assert receipt is not None
    latest = _START + timedelta(milliseconds=50)
    bound = ConditionalFuturesPublicationBound(receipt_sha256=receipt.sha256, utc_latest=latest)
    assert publications.conditional_at(receipt, bound, as_of=latest).eligibility == "research_only"
    with pytest.raises(ValueError, match="does not apply"):
        publications.conditional_at(receipt, bound, as_of=latest - timedelta(microseconds=1))
    other_receipt = publications.observe(now=lambda: latest)
    assert other_receipt is not None
    with pytest.raises(ValueError, match="does not apply"):
        publications.conditional_at(other_receipt, bound, as_of=latest)
    with pytest.raises(FuturesUTCVisibilityError):
        source.confirmable_as_of(_INSTRUMENT.symbol, latest)


def test_replay_rejects_adulteration_and_other_lineage(tmp_path: Path) -> None:
    path = tmp_path / "source.sqlite"
    source = SQLiteFuturesStore(path)
    publications = SQLiteFuturesPublicationStore(source)
    source.write_futures((_oi("1"),), release=lambda: _START)
    receipt = publications.observe(now=lambda: _START)
    assert receipt is not None
    other = SQLiteFuturesPublicationStore(SQLiteFuturesStore(tmp_path / "other.sqlite"))
    with pytest.raises(FuturesPublicationIntegrityError, match="different lineage"):
        other.replay(receipt)
    with pytest.raises(ValueError, match="digest"):
        publications.replay(receipt.model_copy(update={"observed_at": _START + timedelta(days=1)}))
    with closing(sqlite3.connect(path)) as db, db:
        db.execute("UPDATE futures_series_v1 SET observation = ?", (_oi("2").model_dump_json(),))
    with pytest.raises(FuturesPublicationIntegrityError, match="differs from the market row"):
        publications.replay(receipt)


def test_replay_rejects_changed_decimal_text_with_recalculated_digest(tmp_path: Path) -> None:
    source = SQLiteFuturesStore(tmp_path / "source.sqlite")
    publications = SQLiteFuturesPublicationStore(source)
    source.write_futures((_oi("1"),), release=lambda: _START)
    receipt = publications.observe(now=lambda: _START)
    assert receipt is not None
    payload = receipt.model_dump(mode="json", exclude={"sha256"})
    payload["entries"][0]["observation"]["data"]["base_quantity"] = "1.0"
    modified = FuturesPublicationReceipt.model_validate_json(
        json.dumps(payload | {"sha256": _digest(payload)})
    )
    assert modified.entries == receipt.entries
    with pytest.raises(FuturesPublicationIntegrityError, match="differs from the publication"):
        publications.replay(modified)


@pytest.mark.parametrize(
    ("damage", "reason"),
    (
        ("DROP TRIGGER futures_publication_insert_0_v1", "schema is incomplete"),
        ("DROP TABLE futures_publication_entries_v1", "schema is incomplete"),
        ("DROP TABLE futures_publication_lineage_v1", "schema is incomplete"),
        ("DELETE FROM futures_publication_lineage_v1", "lineage is missing"),
        (
            "CREATE TABLE futures_publication_entries_v2 (placeholder TEXT)",
            "schema is incomplete or invalid",
        ),
    ),
)
def test_reopening_rejects_damaged_installation_without_repair(
    tmp_path: Path, damage: str, reason: str
) -> None:
    path = tmp_path / "source.sqlite"
    source = SQLiteFuturesStore(path)
    publications = SQLiteFuturesPublicationStore(source)
    assert source.write_futures((_oi("1"),), release=lambda: _START) == 1
    receipt = publications.observe(now=lambda: _START)
    assert receipt is not None
    with closing(sqlite3.connect(path)) as db, db:
        db.execute(damage)

    with pytest.raises(FuturesPublicationIntegrityError, match=reason):
        SQLiteFuturesPublicationStore(SQLiteFuturesStore(path))
    with pytest.raises(FuturesPublicationIntegrityError, match=reason):
        publications.observe()
    with pytest.raises(FuturesPublicationIntegrityError, match=reason):
        publications.replay(receipt)

    if damage.startswith("DROP"):
        with closing(sqlite3.connect(path)) as db:
            assert (
                db.execute(
                    "SELECT name FROM sqlite_schema WHERE name = ?", (damage.split()[-1],)
                ).fetchone()
                is None
            )
