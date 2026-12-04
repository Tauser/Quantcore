"""Synthetic clock, transaction and evidence checks for USD-M witnesses."""

import sqlite3
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from datetime import UTC, datetime, timedelta
from pathlib import Path
from threading import Event

import pytest

from quantcore.domain.futures import FuturesObservation, OpenInterest, PerpetualInstrument
from quantcore.market_data.binance_futures import OPEN_INTEREST
from quantcore.market_data.clock import ClockMonitor, ClockOptions
from quantcore.market_data.futures_sqlite import SQLiteFuturesStore
from quantcore.market_data.futures_witness import FuturesSeriesWitness, observe_futures_series

pytestmark = pytest.mark.synthetic
_START = datetime(2026, 1, 1, tzinfo=UTC)
_READ_START = _START + timedelta(seconds=15)
_OBSERVED = _READ_START + timedelta(milliseconds=100)
_INSTRUMENT = PerpetualInstrument(
    symbol="BTCUSDT", base_asset="BTC", quote_asset="USDT", margin_asset="USDT"
)
_POPULATION = "open_interest:snapshot"


def _oi(quantity: str) -> FuturesObservation:
    return FuturesObservation(
        instrument=_INSTRUMENT,
        transport="rest",
        resource=OPEN_INTEREST,
        event_at=_START,
        published_at=None,
        collected_at=_START,
        processed_at=_START,
        available_at=_START,
        temporal_status="qualified",
        data=OpenInterest(base_quantity=quantity),
    )


def _clock(
    *,
    healthy: bool = True,
    observed: datetime = _OBSERVED,
    at_observation: Callable[[], None] | None = None,
) -> ClockMonitor:
    samples = iter((_READ_START, observed))
    ticks = iter((1.0, 1.1))

    def now() -> datetime:
        stamp = next(samples)
        if stamp == observed and at_observation is not None:
            at_observation()
        return stamp

    clock = ClockMonitor(ClockOptions(), now, lambda: next(ticks))
    if healthy:
        clock.observe(_READ_START, _READ_START, 0.0, 1.0)
    return clock


def _observe(store: SQLiteFuturesStore, clock: ClockMonitor) -> FuturesSeriesWitness:
    return observe_futures_series(store, instrument=_INSTRUMENT, series=_POPULATION, clock=clock)


def test_witness_round_trips_and_only_authorizes_its_exact_observed_cutoff(tmp_path: Path) -> None:
    store = SQLiteFuturesStore(tmp_path / "futures.db")
    original = _oi("2")
    divergent = _oi("3")
    first_commit = _START + timedelta(seconds=3)
    last_commit = _START + timedelta(seconds=5)
    assert store.write_futures((original,), release=lambda: first_commit) == 1
    assert store.write_futures((divergent,), release=lambda: last_commit) == 1

    witness = _observe(store, _clock())
    assert witness.observed_at == _OBSERVED
    assert witness.clock_quality == "qualified"
    assert witness.series == _POPULATION and witness.instrument == _INSTRUMENT
    assert [row.data for row in witness.variants] == [original.data, divergent.data]
    assert [row.committed_at for row in witness.variants] == [first_commit, last_commit]
    copies = witness.observations_at(_OBSERVED)
    assert all(row.committed_at == _OBSERVED for row in copies)
    assert [row.data for row in copies] == [row.data for row in witness.variants]
    for offset in (-1, 1):
        with pytest.raises(ValueError, match="exact observation cutoff"):
            witness.observations_at(_OBSERVED + timedelta(microseconds=offset))
    assert FuturesSeriesWitness.model_validate_json(witness.model_dump_json()) == witness
    assert _observe(store, _clock()).sha256 == witness.sha256
    with pytest.raises(ValueError, match="digest does not match"):
        FuturesSeriesWitness.model_validate(witness.model_dump() | {"variants": ()})


@pytest.mark.parametrize("healthy", (True, False))
def test_clock_jump_or_missing_health_cannot_authorize_observations(
    tmp_path: Path, healthy: bool
) -> None:
    store = SQLiteFuturesStore(tmp_path / "futures.db")
    store.write_futures((_oi("2"),), release=lambda: _START)
    observed = _OBSERVED + timedelta(seconds=2) if healthy else _OBSERVED
    witness = _observe(store, _clock(healthy=healthy, observed=observed))
    assert witness.clock_quality == "clock_unqualified"
    assert witness.clock_generation == int(healthy)
    assert len(witness.variants) == 1
    with pytest.raises(ValueError, match="clock is not qualified"):
        witness.observations_at(witness.observed_at)


def test_pending_writer_certificate_cannot_enter_the_witness_snapshot(tmp_path: Path) -> None:
    path = tmp_path / "futures.db"
    store = SQLiteFuturesStore(path)
    first, revised = _oi("2"), _oi("3")
    store.write_futures((first,), release=lambda: _START)
    certificate_pending = Event()
    publish = Event()
    release_stamp = _START + timedelta(seconds=10)

    def release() -> datetime:
        certificate_pending.set()
        assert publish.wait(5)
        return release_stamp

    def attempt_concurrent_write() -> None:
        publish.set()
        with (
            closing(sqlite3.connect(path, timeout=0)) as competitor,
            pytest.raises(sqlite3.OperationalError, match="locked"),
        ):
            competitor.execute("BEGIN IMMEDIATE")

    with ThreadPoolExecutor(max_workers=1) as executor:
        writer = executor.submit(store.write_futures, (revised,), release=release)
        try:
            assert certificate_pending.wait(5)
            witness = _observe(store, _clock(at_observation=attempt_concurrent_write))
        finally:
            publish.set()
        assert writer.result(timeout=5) == 1
    assert [row.data for row in witness.observations_at(witness.observed_at)] == [first.data]
    assert len(store.audit_series_as_of(_INSTRUMENT.symbol, _POPULATION, _OBSERVED)) == 2
    after_publication = _observe(store, _clock(observed=_OBSERVED + timedelta(milliseconds=1)))
    assert len(after_publication.observations_at(after_publication.observed_at)) == 2
    assert after_publication.sha256 != witness.sha256


@pytest.mark.parametrize("altered", ("fingerprint", "source"))
def test_witness_rejects_rows_inconsistent_with_sqlite_index(tmp_path: Path, altered: str) -> None:
    path = tmp_path / "futures.db"
    store = SQLiteFuturesStore(path)
    store.write_futures((_oi("2"),), release=lambda: _START)
    with closing(sqlite3.connect(path)) as db, db:
        query = (
            "UPDATE futures_series_v1 SET fingerprint = ?"
            if altered == "fingerprint"
            else "UPDATE futures_series_v1 SET source = ?"
        )
        db.execute(query, ("changed",))
    with pytest.raises(ValueError, match="does not match its indexed evidence"):
        _observe(store, _clock())


def test_trusted_observation_rejects_certificate_dated_after_the_read(tmp_path: Path) -> None:
    store = SQLiteFuturesStore(tmp_path / "futures.db")
    store.write_futures((_oi("2"),), release=lambda: _OBSERVED + timedelta(microseconds=1))
    with pytest.raises(ValueError, match="outside its population or observation"):
        _observe(store, _clock())


@pytest.mark.parametrize("jump", (False, True))
def test_v2_persists_both_markers_under_one_writer_barrier(tmp_path: Path, jump: bool) -> None:
    from quantcore.market_data.futures_witness_store import SQLiteFuturesWitnessStore

    path = tmp_path / "source.db"
    store = SQLiteFuturesStore(path)
    store.write_futures((_oi("2"),), release=lambda: _START)
    last = _OBSERVED + timedelta(seconds=2 if jump else 0, milliseconds=10)
    samples = iter((_READ_START, _OBSERVED, last))
    ticks = iter((1.0, 1.1, 1.11))

    def read_locked() -> datetime:
        with (
            closing(sqlite3.connect(path, timeout=0)) as other,
            pytest.raises(sqlite3.OperationalError, match="locked"),
        ):
            other.execute("BEGIN IMMEDIATE")
        return next(samples)

    clock = ClockMonitor(ClockOptions(), read_locked, lambda: next(ticks))
    clock.observe(_READ_START, _READ_START, 0.0, 1.0)
    witness = observe_futures_series(
        store, instrument=_INSTRUMENT, series=_POPULATION, clock=clock, capture_barrier=True
    )
    assert witness.version == 2 and witness.barrier is not None
    assert witness.observed_at == _OBSERVED and witness.barrier.before_unlock_at == last
    assert (witness.barrier.after_read_tick, witness.barrier.before_unlock_tick) == (1.1, 1.11)
    assert witness.clock_quality == ("clock_unqualified" if jump else "qualified")
    assert witness.barrier.before_unlock_generation == int(jump)
    receipts = SQLiteFuturesWitnessStore(tmp_path / "receipts.db")
    assert receipts.save(witness) and receipts.get(witness.sha256) == witness
    with pytest.raises(ValueError, match="only v2"):
        FuturesSeriesWitness.model_validate(witness.model_dump() | {"version": 1})
    with closing(sqlite3.connect(path, timeout=0)) as other:
        other.execute("BEGIN IMMEDIATE")
