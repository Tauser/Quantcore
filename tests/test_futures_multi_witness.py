"""Synthetic checks for multi-population writer barriers and receipt integrity."""

import sqlite3
from collections.abc import Callable
from contextlib import closing
from datetime import datetime, timedelta
from pathlib import Path

import pytest
from test_futures_witness import _INSTRUMENT, _OBSERVED, _READ_START, _START, _oi

from quantcore.domain.futures import FuturesObservation, IndexPrice, MarkPrice
from quantcore.market_data.clock import ClockMonitor, ClockOptions
from quantcore.market_data.futures_multi_witness import (
    FuturesMultiSeriesWitness,
    observe_futures_populations,
)
from quantcore.market_data.futures_sqlite import SQLiteFuturesStore
from quantcore.market_data.futures_witness import _digest
from quantcore.market_data.futures_witness_store import SQLiteFuturesWitnessStore

pytestmark = pytest.mark.synthetic
_SERIES = ("index_price", "mark_price")
_LAST = _OBSERVED + timedelta(milliseconds=10)


def _price(data: MarkPrice | IndexPrice) -> FuturesObservation:
    return FuturesObservation.model_validate(
        _oi("1").model_dump()
        | {
            "data": data,
            "resource": "btcusdt@markPrice@1s",
            "transport": "websocket",
            "published_at": _START,
        }
    )


def _clock(
    *,
    healthy: bool = True,
    jump: bool = False,
    on_read: Callable[[], None] | None = None,
    shift: timedelta = timedelta(),
) -> ClockMonitor:
    last = _LAST + (timedelta(seconds=2) if jump else timedelta())
    times = iter((_READ_START, _OBSERVED, last))
    ticks = iter((1.0, 1.1, 1.11))

    def now() -> datetime:
        if on_read is not None:
            on_read()
        return next(times) + shift

    clock = ClockMonitor(ClockOptions(), now, lambda: next(ticks))
    if healthy:
        clock.observe(_READ_START + shift, _READ_START + shift, 0, 1.0)
    return clock


def _capture(
    store: SQLiteFuturesStore,
    clock: ClockMonitor,
    series: tuple[str, ...] = _SERIES,
) -> FuturesMultiSeriesWitness:
    return observe_futures_populations(store, instrument=_INSTRUMENT, series=series, clock=clock)


def test_shared_cutoff_and_canonical_exact_populations(tmp_path: Path) -> None:
    store = SQLiteFuturesStore(tmp_path / "source.db")
    mark, index = _price(MarkPrice(price="2")), _price(IndexPrice(price="3"))
    commit = _START + timedelta(seconds=1)
    store.write_futures((mark, index, _oi("1")), release=lambda: commit)

    witness = _capture(store, _clock(), tuple(reversed(_SERIES)))
    assert witness.clock_quality == "qualified"
    assert witness.observed_at == _OBSERVED
    assert witness.barrier.before_unlock_at == _LAST
    assert witness.eligibility == "research_only"
    assert tuple(child.series for child in witness.witnesses) == _SERIES
    assert witness.sha256 == _capture(store, _clock()).sha256
    assert FuturesMultiSeriesWitness.model_validate_json(witness.model_dump_json()) == witness
    receipts = SQLiteFuturesWitnessStore(tmp_path / "receipts.db")
    for name, row in zip(_SERIES, (index, mark), strict=True):
        child = witness.population(name)
        assert child.version == 2 and child.barrier == witness.barrier
        assert child.variants == (row.model_copy(update={"committed_at": commit}),)
        assert child.observations_at(witness.observed_at) == (
            row.model_copy(update={"committed_at": _OBSERVED}),
        )
        with pytest.raises(ValueError, match="exact observation cutoff"):
            child.observations_at(commit)
        assert receipts.save(child) and receipts.get(child.sha256) == child
    with pytest.raises(ValueError, match="does not contain population"):
        witness.population("open_interest:snapshot")
    with pytest.raises(ValueError, match="digest does not match"):
        FuturesMultiSeriesWitness.model_validate(witness.model_dump() | {"sha256": "0" * 64})

    empty = _capture(store, _clock(), ("index_price", "liquidation"))
    assert not empty.population("liquidation").variants


@pytest.mark.parametrize("series", [(), ("index_price",), ("mark_price", "mark_price")])
def test_rejects_missing_or_duplicate_populations(tmp_path: Path, series: tuple[str, ...]) -> None:
    store = SQLiteFuturesStore(tmp_path / "source.db")
    with pytest.raises(ValueError, match="at least two distinct populations"):
        _capture(store, _clock(), series)
    with pytest.raises(ValueError, match="exact nonblank population names"):
        _capture(store, _clock(), ("index_price", " mark_price"))


def test_valid_child_receipts_from_distinct_observations_cannot_be_spliced(tmp_path: Path) -> None:
    store = SQLiteFuturesStore(tmp_path / "source.db")
    first = _capture(store, _clock())
    second = _capture(store, _clock(shift=timedelta(microseconds=1)))
    for children, message in (
        ((first.witnesses[0], second.witnesses[1]), "share the instrument"),
        ((first.witnesses[0], first.witnesses[0]), "distinct populations"),
        (tuple(reversed(first.witnesses)), "canonical order"),
    ):
        payload = first.model_dump(mode="json", exclude={"sha256"})
        payload["witnesses"] = [child.model_dump(mode="json") for child in children]
        with pytest.raises(ValueError, match=message):
            FuturesMultiSeriesWitness.model_validate_json(
                first.model_copy(
                    update={"witnesses": children, "sha256": _digest(payload)}
                ).model_dump_json()
            )


@pytest.mark.parametrize(("healthy", "jump"), [(False, False), (True, True)])
def test_unqualified_clock_disables_every_population(
    tmp_path: Path, healthy: bool, jump: bool
) -> None:
    store = SQLiteFuturesStore(tmp_path / "source.db")
    witness = _capture(store, _clock(healthy=healthy, jump=jump))
    assert witness.clock_quality == "clock_unqualified"
    assert witness.barrier.before_unlock_generation == int(jump)
    for child in witness.witnesses:
        assert child.clock_quality == witness.clock_quality
        with pytest.raises(ValueError, match="clock is not qualified"):
            child.observations_at(witness.observed_at)


def test_writer_excluded_during_both_reads_and_clock_markers(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    path = tmp_path / "source.db"
    store = SQLiteFuturesStore(path)
    mark, index = _price(MarkPrice(price="2")), _price(IndexPrice(price="3"))
    store.write_futures((mark, index), release=lambda: _START)
    queries: list[str] = []

    def probe_writer() -> None:
        with (
            closing(sqlite3.connect(path, timeout=0)) as competitor,
            pytest.raises(sqlite3.OperationalError, match="locked"),
        ):
            competitor.execute("BEGIN IMMEDIATE")

    class Connection(sqlite3.Connection):
        def execute(self, sql, parameters=(), /):
            cursor = super().execute(sql, parameters)
            if sql.startswith("SELECT event_key"):
                probe_writer()
                queries.append(parameters[1])
            return cursor

    with monkeypatch.context() as patch:
        patch.setattr(store, "_connect", lambda: sqlite3.connect(path, factory=Connection))
        before = _capture(store, _clock(on_read=probe_writer))
    assert queries == list(_SERIES)
    revised = _price(MarkPrice(price="4"))
    assert store.write_futures((revised,), release=lambda: _START) == 1
    after = _capture(store, _clock())
    assert len(before.population("mark_price").variants) == 1
    assert len(after.population("mark_price").variants) == 2
    assert before.sha256 != after.sha256


def test_future_certificate_in_either_population_invalidates_capture(tmp_path: Path) -> None:
    store = SQLiteFuturesStore(tmp_path / "source.db")
    store.write_futures((_price(IndexPrice(price="3")),), release=lambda: _START)
    store.write_futures(
        (_price(MarkPrice(price="2")),), release=lambda: _OBSERVED + timedelta(microseconds=1)
    )
    with pytest.raises(ValueError, match="outside its population or observation"):
        _capture(store, _clock())
