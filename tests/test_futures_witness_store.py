"""Synthetic persistence, restart and corruption checks for visibility receipts."""

import sqlite3
from contextlib import closing

import pytest
from test_futures_witness import _START, _clock, _observe, _oi

from quantcore.market_data.futures_sqlite import SQLiteFuturesStore
from quantcore.market_data.futures_witness_store import (
    FuturesWitnessIntegrityError,
    SQLiteFuturesWitnessStore,
)

pytestmark = pytest.mark.synthetic


def test_witness_store_restart_idempotence_and_corruption(tmp_path):
    source = SQLiteFuturesStore(tmp_path / "source.sqlite")
    source.write_futures((_oi("2"),), release=lambda: _START)
    witness = _observe(source, _clock())
    path = tmp_path / "witness.sqlite"
    store = SQLiteFuturesWitnessStore(path)
    assert store.save(witness) is True
    assert store.save(witness) is False
    assert SQLiteFuturesWitnessStore(path).get(witness.sha256) == witness
    assert store.get("missing") is None
    with closing(sqlite3.connect(path)) as db, db:
        db.execute("UPDATE futures_series_witnesses_v1 SET payload = ?", ("{}",))
    with pytest.raises(FuturesWitnessIntegrityError, match="checksum"):
        store.get(witness.sha256)


def test_rejects_source_database_as_witness_store(tmp_path):
    path = tmp_path / "source.sqlite"
    SQLiteFuturesStore(path)
    with pytest.raises(FuturesWitnessIntegrityError, match="dedicated"):
        SQLiteFuturesWitnessStore(path)
