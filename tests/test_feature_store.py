"""SQLite snapshot tests using synthetic feature inputs."""

from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from pathlib import Path

import pytest

from quantcore.quantitative.contracts import MetricParameters, Sample, SeriesId
from quantcore.quantitative.feature_engine import FeatureEngine, FeatureSnapshot
from quantcore.quantitative.feature_store import (
    MAX_PAGE_SIZE,
    FeatureSnapshotConflictError,
    SQLiteFeatureStore,
)

pytestmark = pytest.mark.synthetic
_START = datetime(2026, 1, 1, tzinfo=UTC)
_STEP = timedelta(seconds=1)
_VALUE = Decimal("123456789012345678901234567890.1234567890123456789")
_SERIES = SeriesId(
    venue="fixture",
    market="spot",
    instrument="AAA/BBB",
    source="test",
    dataset="closed",
    version="1",
    unit="BBB",
)


def _snapshot(endpoint: int, series: SeriesId = _SERIES) -> FeatureSnapshot:
    end = _START + endpoint * _STEP
    return FeatureEngine(cache_capacity=0).snapshot(
        series=series,
        samples=(
            Sample(end_at=end - _STEP, available_at=end - _STEP, value=_VALUE, reference="first"),
            Sample(end_at=end, available_at=end, value=_VALUE, reference="last"),
        ),
        as_of=end,
        window_end=end,
        parameters=MetricParameters(window_size=2, min_samples=2, step=_STEP),
        metrics=("mean",),
        complete_revision_set=True,
    )


def test_selected_snapshot_survives_restart_and_duplicate_retry(tmp_path: Path) -> None:
    path = tmp_path / "nested" / "features.db"
    first, other = _snapshot(2), _snapshot(3)
    store = SQLiteFeatureStore(path)
    assert store.save(first)
    reopened = SQLiteFeatureStore(path)
    assert not reopened.save(first)
    assert reopened.get(first.identity) == first
    assert reopened.get(other.identity) is None
    restored = reopened.page(_SERIES).snapshots
    assert restored == (first,)
    assert restored[0].features[0].value == _VALUE
    assert restored[0].features[0].references == ("first", "last")


def test_equivalent_decimal_representation_is_an_idempotent_retry(tmp_path: Path) -> None:
    store = SQLiteFeatureStore(tmp_path / "features.db")
    original = _snapshot(2)
    same_value = original.features[0].model_copy(update={"value": Decimal(f"{_VALUE}00")})
    retry = original.model_copy(update={"features": (same_value,)})
    assert retry.model_dump_json() != original.model_dump_json()
    assert store.save(original)
    assert not store.save(retry)
    assert store.get(original.identity).model_dump_json() == original.model_dump_json()


def test_divergent_content_with_same_identity_does_not_replace_snapshot(tmp_path: Path) -> None:
    path = tmp_path / "features.db"
    original = _snapshot(2)
    divergent_result = original.features[0].model_copy(update={"value": Decimal("7.5")})
    divergent = original.model_copy(update={"features": (divergent_result,)})
    assert SQLiteFeatureStore(path).save(original)
    with pytest.raises(FeatureSnapshotConflictError, match="divergent content"):
        SQLiteFeatureStore(path).save(divergent)
    assert SQLiteFeatureStore(path).get(original.identity) == original


def test_concurrent_writers_insert_the_same_snapshot_once(tmp_path: Path) -> None:
    path = tmp_path / "features.db"
    first, second = SQLiteFeatureStore(path), SQLiteFeatureStore(path)
    snapshot = _snapshot(2)
    with ThreadPoolExecutor(max_workers=2) as executor:
        results = list(executor.map(lambda store: store.save(snapshot), (first, second)))
    assert sorted(results) == [False, True]
    assert first.page(_SERIES).snapshots == (snapshot,)


def test_page_resumes_after_restart_and_isolates_full_series(tmp_path: Path) -> None:
    path = tmp_path / "features.db"
    isolated = _SERIES.model_copy(update={"source": "another-source"})
    store = SQLiteFeatureStore(path)
    first, second, third, unrelated = (
        _snapshot(4),
        _snapshot(3),
        _snapshot(2),
        _snapshot(2, isolated),
    )
    for snapshot in (first, unrelated, second):
        assert store.save(snapshot)
    page = store.page(_SERIES, limit=1)
    assert page.snapshots == (first,)
    assert page.next_cursor == first.identity

    reopened = SQLiteFeatureStore(path)
    assert reopened.save(third)
    resumed = reopened.page(_SERIES, limit=2, after=page.next_cursor)
    assert resumed.snapshots == (second, third)
    assert resumed.next_cursor is None
    assert reopened.page(isolated, limit=1).snapshots == (unrelated,)
    assert reopened.page(_SERIES, after=third.identity).snapshots == ()
    for invalid_cursor in (unrelated.identity, "absent"):
        with pytest.raises(ValueError, match="cursor"):
            reopened.page(_SERIES, after=invalid_cursor)


@pytest.mark.parametrize("limit", (0, -1, MAX_PAGE_SIZE + 1, True, 1.5))
def test_page_limit_rejects_unbounded_or_noninteger_values(tmp_path: Path, limit: int) -> None:
    store = SQLiteFeatureStore(tmp_path / "features.db")
    with pytest.raises(ValueError, match="limit must be an integer"):
        store.page(_SERIES, limit=limit)
