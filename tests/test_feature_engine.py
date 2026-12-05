"""Synthetic causal snapshot, revision and graph invariants."""

from datetime import UTC, datetime, timedelta
from decimal import Decimal

import pytest

from quantcore.quantitative.contracts import MetricParameters, Sample, SeriesId
from quantcore.quantitative.feature_engine import FeatureEngine, IncrementalFeatureEngine
from quantcore.quantitative.feature_registry import (
    FeatureDefinition,
    FeatureRegistry,
    source_catalog,
)

pytestmark = pytest.mark.synthetic
T = datetime(2026, 1, 1, tzinfo=UTC)
SERIES = SeriesId(
    venue="test",
    market="spot",
    instrument="BTC",
    source="test",
    dataset="close",
    version="1",
    unit="USD",
)
PARAMS = MetricParameters(window_size=2, min_samples=2, step=timedelta(seconds=1))


def sample(second, value, release=None):
    return Sample(
        end_at=T + timedelta(seconds=second),
        available_at=T + timedelta(seconds=release or second),
        value=Decimal(value),
        reference=f"{second}:{value}",
    )


def test_snapshot_cutoff_cache_revision_and_isolation():
    engine = FeatureEngine(cache_capacity=2)
    rows = [sample(1, "2"), sample(2, "4"), sample(2, "9", 4)]
    args = dict(
        series=SERIES,
        samples=rows,
        window_end=T + timedelta(seconds=2),
        parameters=PARAMS,
        metrics=("mean", "sum", "normalization_min_max"),
        complete_revision_set=True,
    )
    original = engine.snapshot(**args, as_of=T + timedelta(seconds=3))
    assert original.features[0].value == 3 and original.features[1].value == 6
    assert original.features[2].value == 1 and original.features[2].unit == "1"
    assert engine.snapshot(**args, as_of=T + timedelta(seconds=3)) == original
    revised = engine.snapshot(**args, as_of=T + timedelta(seconds=4))
    assert revised.features[0].quality == "conflict" and revised.features[0].value is None
    assert revised.identity != original.identity
    assert (
        engine.snapshot(**{**args, "samples": rows[:2]}, as_of=T + timedelta(seconds=3)) == original
    )
    with pytest.raises(ValueError, match="complete revision"):
        engine.snapshot(**{**args, "complete_revision_set": False}, as_of=T + timedelta(seconds=3))


def definition(name, dependencies=()):
    return FeatureDefinition(
        id=name,
        version="1",
        family="test",
        formula="x",
        parameters=(),
        dependencies=dependencies,
        output_type="decimal",
        unit="1",
        timeframes=("1m",),
        warm_up="1",
        frequency="event",
        quality="valid",
        nature="descriptive",
        causal_policy="observed",
    )


def test_dependency_order_cycle_and_missing_version():
    base, child = definition("base"), definition("child", (("base", "1"),))
    registry = FeatureRegistry((child, base))
    assert registry.order((("child", "1"),)) == (base, child)
    calls = []

    def calculate(definition, dependencies):
        calls.append(definition.id)
        return 1 + sum(dependencies)

    assert registry.evaluate((("base", "1"), ("child", "1")), calculate) == (1, 2)
    assert calls == ["base", "child"]
    with pytest.raises(ValueError, match="unknown feature version"):
        FeatureRegistry((definition("child", (("base", "2"),)), base))
    with pytest.raises(ValueError, match="cyclic"):
        FeatureRegistry((definition("a", (("b", "1"),)), definition("b", (("a", "1"),))))
    assert {"statistics", "indicators", "orderflow", "derivatives", "normalizations"} == set(
        source_catalog()
    )


def test_incremental_matches_each_batch_prefix_and_rejects_future():
    incremental = IncrementalFeatureEngine(series=SERIES, parameters=PARAMS, metrics=("mean",))
    batch = FeatureEngine(cache_capacity=0)
    rows = [sample(1, "2"), sample(2, "4"), sample(2, "9", 4)]
    for index, row in enumerate(rows):
        result = incremental.advance(
            (row,), as_of=row.available_at, window_end=row.end_at, complete_revision_set=True
        )
        expected = batch.snapshot(
            series=SERIES,
            samples=rows[: index + 1],
            as_of=row.available_at,
            window_end=row.end_at,
            parameters=PARAMS,
            metrics=("mean",),
            complete_revision_set=True,
        )
        assert result == expected
    with pytest.raises(ValueError, match="not yet available"):
        incremental.advance(
            (sample(3, "8", 6),),
            as_of=T + timedelta(seconds=5),
            window_end=T + timedelta(seconds=3),
            complete_revision_set=True,
        )


def test_commit_group_is_atomic_and_inputs_cannot_change_a_closed_cutoff():
    engine = IncrementalFeatureEngine(series=SERIES, parameters=PARAMS, metrics=("mean",))
    initial = sample(1, "2", 4)
    variant = sample(2, "4", 4)
    conflict = variant.model_copy(update={"value": Decimal("9")})
    cutoff = variant.available_at
    request = {
        "series": SERIES,
        "parameters": PARAMS,
        "metrics": ("mean",),
        "as_of": cutoff,
        "complete_revision_set": True,
    }
    batch = FeatureEngine()
    with pytest.raises(ValueError, match="complete revision"):
        engine.advance(
            (initial, variant), as_of=cutoff, window_end=variant.end_at, complete_revision_set=False
        )
    group = (conflict, initial, variant)
    first = engine.advance(
        group, as_of=cutoff, window_end=initial.end_at, complete_revision_set=True
    )
    assert first == batch.snapshot(samples=group, window_end=initial.end_at, **request)
    assert first == batch.snapshot(samples=(initial,), window_end=initial.end_at, **request)
    assert first.features[0].references == (initial.reference,)

    second = engine.advance((), as_of=cutoff, window_end=variant.end_at, complete_revision_set=True)
    assert second == batch.snapshot(samples=group, window_end=variant.end_at, **request)
    assert second == batch.snapshot(samples=group[::-1], window_end=variant.end_at, **request)
    assert second.features[0].quality == "conflict"
    with pytest.raises(ValueError, match="already closed"):
        engine.advance(
            (variant,),
            as_of=cutoff + timedelta(seconds=1),
            window_end=variant.end_at,
            complete_revision_set=True,
        )
    assert second == engine.advance(
        (), as_of=cutoff, window_end=variant.end_at, complete_revision_set=True
    )


def test_preceding_endpoint_marks_leading_gap_without_feeding_normalization():
    engine = FeatureEngine()
    parameters = PARAMS.model_copy(update={"window_size": 5})
    available = (sample(1, "999"), sample(6, "6"), sample(7, "9"))
    common = {
        "series": SERIES,
        "window_end": available[-1].end_at,
        "as_of": available[-1].available_at,
        "metrics": ("mean", "normalization_relative"),
        "complete_revision_set": True,
    }
    gap = engine.snapshot(samples=available, parameters=parameters, **common)
    assert [feature.quality for feature in gap.features] == ["gap", "gap"]
    assert all(feature.references == ("6:6", "7:9") for feature in gap.features)
    complete = engine.snapshot(samples=available, parameters=PARAMS, **common)
    assert all(feature.quality == "valid" for feature in complete.features)
    assert complete.features[0].value == Decimal("7.5")
    assert complete.features[1].value == Decimal("0.5")


def test_mean_and_percentile_share_selection_with_individual_effective_parameters():
    first, second = sample(1, "2"), sample(2, "4")
    result = FeatureEngine().snapshot(
        series=SERIES,
        samples=(first, second),
        as_of=second.available_at,
        window_end=second.end_at,
        parameters=PARAMS.model_copy(update={"percentile": Decimal("25")}),
        metrics=("mean", "percentile"),
        complete_revision_set=True,
    )
    mean, percentile = result.features
    assert mean.value == Decimal("3") and mean.parameters.percentile is None
    assert percentile.value == Decimal("2.5")
    assert percentile.parameters.percentile == Decimal("25")


def test_missing_end_is_unavailable_and_hides_future_acquisition():
    first, second = sample(1, "2"), sample(2, "4", 3)
    request = {
        "series": SERIES,
        "as_of": second.end_at,
        "window_end": second.end_at,
        "parameters": PARAMS,
        "metrics": ("mean", "normalization_percentile"),
        "complete_revision_set": True,
    }
    engine = FeatureEngine()
    result = engine.snapshot(samples=(first, second), **request)
    assert result == engine.snapshot(samples=(first,), **request)
    for feature in result.features:
        assert feature.quality == "unavailable" and feature.value is None
        assert feature.available_at is None and feature.references == (first.reference,)


def test_incremental_reclaims_older_events_and_rejects_backward_windows():
    parameters = PARAMS.model_copy(update={"window_size": 1, "min_samples": 1})
    engine = IncrementalFeatureEngine(
        series=SERIES, parameters=parameters, metrics=("mean",), max_observations=2
    )
    batch = FeatureEngine()
    rows = [sample(second, str(second)) for second in range(1, 10)]
    for row in rows:
        result = engine.advance(
            (row,), as_of=row.available_at, window_end=row.end_at, complete_revision_set=True
        )
        assert result == batch.snapshot(
            series=SERIES,
            samples=rows,
            as_of=row.available_at,
            window_end=row.end_at,
            parameters=parameters,
            metrics=("mean",),
            complete_revision_set=True,
        )
    with pytest.raises(ValueError, match="window end cannot move backwards"):
        engine.advance(
            (), as_of=rows[-1].available_at, window_end=rows[-2].end_at, complete_revision_set=True
        )


def test_snapshot_evaluates_shared_rolling_dependencies_once(monkeypatch):
    from quantcore.quantitative import feature_engine

    calls = []
    rolling = feature_engine.RollingWindow

    def counted(metric, series, parameters):
        calls.append(metric)
        return rolling(metric, series, parameters)

    monkeypatch.setattr(feature_engine, "RollingWindow", counted)
    selected = (
        "normalization_min_max",
        "normalization_zscore",
        "mean",
        "normalization_relative",
        "zscore",
    )
    request = dict(
        series=SERIES,
        samples=[sample(1, "2"), sample(2, "4")],
        window_end=T + timedelta(seconds=2),
        as_of=T + timedelta(seconds=2),
        parameters=PARAMS,
        metrics=selected,
        complete_revision_set=True,
    )
    engine = FeatureEngine()
    result = engine.snapshot(**request)
    assert calls == ["mean", "zscore"]
    assert tuple(feature.metric_id for feature in result.features) == selected
    assert tuple(feature.value for feature in result.features) == (1, 1, 3, 1, 1)
    assert engine.snapshot(**request) == result and calls == ["mean", "zscore"]
    flat = engine.snapshot(**(request | {"samples": [sample(1, "2"), sample(2, "2")]}))
    assert [feature.quality for feature in flat.features] == [
        "domain",
        "domain",
        "valid",
        "valid",
        "domain",
    ]
