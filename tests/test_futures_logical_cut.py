"""Synthetic snapshot, rollback and integrity checks for logical USD-M cuts."""

import sqlite3
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from datetime import datetime, timedelta
from pathlib import Path
from threading import Event

import pytest
from test_futures_witness import _INSTRUMENT, _POPULATION, _START, _oi

from quantcore.domain.futures import FuturesObservation, PerpetualInstrument
from quantcore.market_data import futures_logical_cut
from quantcore.market_data.futures_logical_cut import (
    FuturesLogicalCut,
    FuturesLogicalCutIntegrityError,
    SQLiteFuturesLogicalCutStore,
)
from quantcore.market_data.futures_sqlite import SQLiteFuturesStore
from quantcore.market_data.futures_witness import _Row

pytestmark = pytest.mark.synthetic


def test_cuts_preserve_exact_scope_and_legacy_metadata_on_reopen(tmp_path: Path) -> None:
    path = tmp_path / "source.sqlite"
    source = SQLiteFuturesStore(path)
    first = _oi("1")
    other_period = first.model_copy(update={"data": first.data.model_copy(update={"period": "5m"})})
    with closing(sqlite3.connect(path)) as db:
        schema = db.execute("PRAGMA table_info(futures_series_v1)").fetchall()
    assert source.write_futures((first, other_period), release=lambda: _START) == 2

    cuts = SQLiteFuturesLogicalCutStore(source)
    captured = cuts.capture(_INSTRUMENT, _POPULATION)
    periodic = cuts.capture(_INSTRUMENT, "open_interest:5m")
    missing = cuts.capture(_INSTRUMENT.model_copy(update={"symbol": "ETHUSDT"}), _POPULATION)
    assert captured.sequence == 1 and periodic.sequence == 2 and missing.sequence == 3
    assert captured.eligibility == "research_only"
    assert captured.variants == (first.model_copy(update={"committed_at": _START}),)
    assert periodic.variants == (other_period.model_copy(update={"committed_at": _START}),)
    assert missing.variants == ()
    assert FuturesLogicalCut.model_validate_json(captured.model_dump_json()) == captured
    assert "observed_at" not in captured.model_dump() and "as_of" not in captured.model_dump()

    with pytest.raises(ValueError, match="indexed evidence"):
        cuts.capture(_INSTRUMENT.model_copy(update={"margin_asset": "USDC"}), _POPULATION)
    revised = _oi("3")
    release = _START + timedelta(seconds=1)
    assert source.write_futures((revised,), release=lambda: release) == 1
    reopened = SQLiteFuturesLogicalCutStore(SQLiteFuturesStore(path))
    assert reopened.replay(captured.reference) == captured
    updated = reopened.capture(_INSTRUMENT, _POPULATION)
    assert updated.source_id == captured.source_id
    assert updated.sequence == 4
    assert updated.variants == (
        *captured.variants,
        revised.model_copy(update={"committed_at": release}),
    )
    assert len(source.audit_series_as_of(_INSTRUMENT.symbol, _POPULATION, release)) == 2
    with closing(sqlite3.connect(path)) as db:
        assert db.execute("SELECT * FROM futures_schema").fetchall() == [(1,)]
        assert db.execute("PRAGMA table_info(futures_series_v1)").fetchall() == schema


def test_capture_cannot_include_certificate_published_after_its_writer_barrier(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    path = tmp_path / "source.sqlite"
    source = SQLiteFuturesStore(path)
    cuts = SQLiteFuturesLogicalCutStore(source)
    first = _oi("1")
    revised = _oi("3")
    assert source.write_futures((first,), release=lambda: _START) == 1
    pending_certificate = Event()
    publish_certificate = Event()
    original_variant = futures_logical_cut._variant

    def release() -> datetime:
        pending_certificate.set()
        assert publish_certificate.wait(5)
        return _START

    def verify_barrier(
        row: _Row, instrument: PerpetualInstrument, series: str
    ) -> FuturesObservation:
        with closing(sqlite3.connect(path, timeout=0)) as competitor:
            assert competitor.execute(
                "SELECT count(*) FROM futures_logical_cuts_v1"
            ).fetchone() == (0,)
            with pytest.raises(sqlite3.OperationalError, match="locked"):
                competitor.execute("BEGIN IMMEDIATE")
        publish_certificate.set()
        return original_variant(row, instrument, series)

    with ThreadPoolExecutor(max_workers=1) as executor:
        pending = executor.submit(source.write_futures, (revised,), release=release)
        try:
            assert pending_certificate.wait(5)
            with monkeypatch.context() as patch:
                patch.setattr(futures_logical_cut, "_variant", verify_barrier)
                before = cuts.capture(_INSTRUMENT, _POPULATION)
        finally:
            publish_certificate.set()
        assert pending.result(timeout=5) == 1
    after = cuts.capture(_INSTRUMENT, _POPULATION)
    assert after.sequence == before.sequence + 1
    assert tuple(variant.data for variant in before.variants) == (first.data,)
    assert {variant.data for variant in after.variants} == {first.data, revised.data}
    assert cuts.replay(before.reference) == before


def test_concurrent_captures_persist_distinct_contiguous_sequences(tmp_path: Path) -> None:
    source = SQLiteFuturesStore(tmp_path / "source.sqlite")
    cuts = SQLiteFuturesLogicalCutStore(source)
    source.write_futures((_oi("1"),), release=lambda: _START)
    with ThreadPoolExecutor(max_workers=4) as executor:
        pending = [executor.submit(cuts.capture, _INSTRUMENT, _POPULATION) for _ in range(8)]
        captured = [future.result(timeout=10) for future in pending]
    assert {cut.sequence for cut in captured} == set(range(1, 9))
    assert len({cut.sha256 for cut in captured}) == 8
    assert all(cuts.replay(cut.reference) == cut for cut in captured)


def test_failed_insert_rolls_back_the_capture_sequence(tmp_path: Path) -> None:
    path = tmp_path / "source.sqlite"
    cuts = SQLiteFuturesLogicalCutStore(SQLiteFuturesStore(path))
    first = cuts.capture(_INSTRUMENT, _POPULATION)
    with closing(sqlite3.connect(path)) as db, db:
        db.execute("""
            CREATE TRIGGER abort_new_cut AFTER INSERT ON futures_logical_cuts_v1
            BEGIN SELECT raise(ABORT, 'simulated cut write failure'); END
            """)
    with pytest.raises(sqlite3.IntegrityError, match="simulated cut write failure"):
        cuts.capture(_INSTRUMENT, _POPULATION)
    with closing(sqlite3.connect(path)) as db, db:
        assert db.execute("SELECT sequence FROM futures_logical_cuts_v1").fetchall() == [(1,)]
        db.execute("DROP TRIGGER abort_new_cut")
    reopened = SQLiteFuturesLogicalCutStore(SQLiteFuturesStore(path))
    assert reopened.replay(first.reference) == first
    assert reopened.capture(_INSTRUMENT, _POPULATION).sequence == 2


def test_replay_detects_wrong_database_missing_cut_and_corrupted_payload(tmp_path: Path) -> None:
    path = tmp_path / "source.sqlite"
    cuts = SQLiteFuturesLogicalCutStore(SQLiteFuturesStore(path))
    cut = cuts.capture(_INSTRUMENT, _POPULATION)
    other = SQLiteFuturesLogicalCutStore(SQLiteFuturesStore(tmp_path / "other.sqlite"))
    with pytest.raises(ValueError, match="different database lineage"):
        other.replay(cut.reference)
    with pytest.raises(ValueError, match="cut was not found"):
        cuts.replay(cut.reference.model_copy(update={"sequence": cut.sequence + 1}))
    with pytest.raises(ValueError, match="does not match the supplied reference"):
        cuts.replay(cut.reference.model_copy(update={"sha256": "0" * 64}))

    with closing(sqlite3.connect(path)) as db, db:
        db.execute(
            "UPDATE futures_logical_cuts_v1 SET payload = ? WHERE sequence = ?",
            (cut.model_copy(update={"series": "instrument"}).model_dump_json(), cut.sequence),
        )
    with pytest.raises(FuturesLogicalCutIntegrityError, match="payload|failed validation"):
        cuts.replay(cut.reference)
