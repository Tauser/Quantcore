"""Persistence and cursor invariants for synthetic feature bundle inputs."""

import sqlite3
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from pathlib import Path

import pytest

from quantcore.quantitative.contracts import MetricParameters, Sample, SeriesId
from quantcore.quantitative.feature_bundle import FeatureBundle, FeatureBundleEntry
from quantcore.quantitative.feature_bundle_store import (
    FeatureBundleConflictError,
    FeatureBundleIntegrityError,
    SQLiteFeatureBundleStore,
)
from quantcore.quantitative.feature_engine import FeatureEngine
from quantcore.quantitative.feature_store import MAX_PAGE_SIZE, SQLiteFeatureStore

pytestmark = pytest.mark.synthetic
_START = datetime(2026, 1, 1, tzinfo=UTC)
_STEP = timedelta(minutes=1)
_SCOPE = {"venue": "test", "market": "spot", "instrument": "AAA/BBB"}
_SERIES = SeriesId(**_SCOPE, source="fixture", dataset="close", version="1", unit="BBB")
_VALUE = Decimal("123456789012345678901234567890.1234567890123456789")


def _bundle(endpoint: int, series: SeriesId = _SERIES, *, minimum: int = 1) -> FeatureBundle:
    end = _START + endpoint * _STEP
    snapshot = FeatureEngine().snapshot(
        series=series,
        samples=(
            Sample(
                end_at=end - _STEP,
                available_at=end - _STEP,
                value=_VALUE,
                reference="preceding",
            ),
            Sample(end_at=end, available_at=end, value=_VALUE, reference="last"),
        ),
        as_of=end,
        window_end=end,
        parameters=MetricParameters(step=_STEP, window_size=2, min_samples=minimum),
        metrics=("mean",),
        complete_revision_set=True,
    )
    return FeatureBundle.build(
        as_of=end, entries=(FeatureBundleEntry(timeframe="1m", result=snapshot),)
    )


def test_restart_idempotence_and_snapshot_table_coexistence(tmp_path: Path) -> None:
    path = tmp_path / "nested" / "features.db"
    first, not_selected = _bundle(2), _bundle(3)
    snapshots = SQLiteFeatureStore(path)
    snapshot = first.entries[0].result
    assert snapshots.save(snapshot)
    store = SQLiteFeatureBundleStore(path)
    assert store.save(first)

    reopened = SQLiteFeatureBundleStore(path)
    assert not reopened.save(first)
    assert reopened.get(not_selected.identity) is None
    assert reopened.get(snapshot.identity) is None
    assert reopened.get(first.identity) == first
    assert reopened.page(**_SCOPE).bundles == (first,)
    assert SQLiteFeatureStore(path).get(snapshot.identity) == snapshot
    assert SQLiteFeatureStore(path).get(first.identity) is None
    [feature] = reopened.get(first.identity).entries[0].features
    assert feature.value == _VALUE
    assert feature.references == ("preceding", "last")


def test_paging_is_scoped_by_market_venue_and_instrument(tmp_path: Path) -> None:
    path = tmp_path / "features.db"
    store = SQLiteFeatureBundleStore(path)
    scope_variants = (
        {"venue": "other"},
        {"market": "future"},
        {"instrument": "CCC/BBB"},
    )
    unrelated = [
        _bundle(4, _SERIES.model_copy(update=other_scope)) for other_scope in scope_variants
    ]
    first = _bundle(4)
    same_scope_different_source = _bundle(3, _SERIES.model_copy(update={"source": "other"}))
    for bundle in (first, *unrelated, same_scope_different_source):
        assert store.save(bundle)
    page = store.page(**_SCOPE, limit=1)
    assert page.bundles == (first,)
    assert page.next_cursor == first.identity
    reopened = SQLiteFeatureBundleStore(path)
    second = _bundle(2)
    assert reopened.save(second)
    resumed = reopened.page(**_SCOPE, after=page.next_cursor, limit=2)
    assert resumed.bundles == (same_scope_different_source, second)
    assert resumed.next_cursor is None
    assert reopened.page(**_SCOPE, after=second.identity).bundles == ()

    for other_scope, bundle in zip(scope_variants, unrelated, strict=True):
        assert reopened.page(**(_SCOPE | other_scope)).bundles == (bundle,)
        with pytest.raises(ValueError, match="cursor"):
            reopened.page(**_SCOPE, after=bundle.identity)
    with pytest.raises(ValueError, match="cursor"):
        reopened.page(**_SCOPE, after="missing")


def test_changed_parameters_form_distinct_bundles_at_the_same_cutoff(tmp_path: Path) -> None:
    store = SQLiteFeatureBundleStore(tmp_path / "features.db")
    first = _bundle(2, minimum=1)
    second = _bundle(2, minimum=2)
    assert first.as_of == second.as_of and first.identity != second.identity
    assert store.save(first) and store.save(second)
    assert store.page(**_SCOPE).bundles == (first, second)


def test_modified_payload_under_an_old_or_unknown_identity_is_not_saved(tmp_path: Path) -> None:
    store = SQLiteFeatureBundleStore(tmp_path / "features.db")
    original = _bundle(2)
    other = _bundle(3)
    assert store.save(original)
    for forged in (
        other.model_copy(update={"identity": original.identity}),
        other.model_copy(update={"identity": "unknown"}),
    ):
        with pytest.raises(FeatureBundleConflictError, match="divergent content"):
            store.save(forged)

    [entry] = original.entries
    snapshot = entry.result
    [feature] = snapshot.features
    invalid = feature.model_copy(update={"available_at": None})
    invalid_snapshot = snapshot.model_copy(update={"features": (invalid,)})
    altered_entry = entry.model_copy(update={"result": invalid_snapshot})
    with pytest.raises(ValueError, match="valid result must be available"):
        store.save(original.model_copy(update={"entries": (altered_entry,)}))
    assert store.page(**_SCOPE).bundles == (original,)


@pytest.mark.parametrize("column", ("payload", "instrument"))
def test_divergent_stored_record_fails_closed(tmp_path: Path, column: str) -> None:
    path = tmp_path / "features.db"
    store = SQLiteFeatureBundleStore(path)
    original = _bundle(2)
    assert store.save(original)
    with closing(sqlite3.connect(path, autocommit=False)) as db, db:
        if column == "payload":
            query = "UPDATE feature_bundles_v1 SET payload = ? WHERE identity = ?"
            value = _bundle(3).model_dump_json()
        else:
            query = "UPDATE feature_bundles_v1 SET instrument = ? WHERE identity = ?"
            value = "WRONG/BBB"
        db.execute(query, (value, original.identity))
    with pytest.raises(FeatureBundleIntegrityError, match="payload does not match its index"):
        store.get(original.identity)
    with pytest.raises(FeatureBundleConflictError, match="divergent content"):
        store.save(original)


def test_concurrent_equivalent_writes_insert_once(tmp_path: Path) -> None:
    path = tmp_path / "features.db"
    stores = (SQLiteFeatureBundleStore(path), SQLiteFeatureBundleStore(path))
    bundle = _bundle(2)
    with ThreadPoolExecutor(max_workers=2) as executor:
        results = tuple(executor.map(lambda store: store.save(bundle), stores))
    assert sorted(results) == [False, True]
    assert stores[0].page(**_SCOPE).bundles == (bundle,)


@pytest.mark.parametrize("limit", (0, -1, MAX_PAGE_SIZE + 1, True, 1.5))
def test_page_limit_rejects_invalid_values(tmp_path: Path, limit: int) -> None:
    store = SQLiteFeatureBundleStore(tmp_path / "features.db")
    with pytest.raises(ValueError, match="limit must be an integer"):
        store.page(**_SCOPE, limit=limit)
