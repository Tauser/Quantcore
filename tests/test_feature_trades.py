"""Synthetic versioned trade features evaluated over shared observations."""

from collections.abc import Iterable, Mapping
from dataclasses import replace
from datetime import timedelta
from decimal import Decimal

import pytest
from test_orderflow_trades import SPOT, START, _obs, _time, _trade

from quantcore.domain.microstructure import MicroObservation
from quantcore.quantitative import feature_trades
from quantcore.quantitative.feature_registry import FEATURE_REGISTRY, FeatureKey, FeatureRegistry
from quantcore.quantitative.feature_trades import (
    CVDParameters,
    TradeFeatureParameters,
    VolumeProfileParameters,
    evaluate_trade_features_as_of,
)
from quantcore.quantitative.orderflow_cvd import CumulativeVolumeDelta, cumulative_volume_delta
from quantcore.quantitative.orderflow_profile import VolumeProfileResult, volume_profile
from quantcore.quantitative.orderflow_trades import TradeFlowResult, select_trades, trade_flow

pytestmark = pytest.mark.synthetic

_FLOW = ("orderflow.trade_flow", "1")
_CVD = ("orderflow.cumulative_volume_delta", "1")
_PROFILE = ("orderflow.volume_profile", "1")
_RESET = timedelta(seconds=3)
_GRID = VolumeProfileParameters(Decimal("0.1"), 10, Decimal("0.75"))
_SELECTED: dict[FeatureKey, TradeFeatureParameters] = {
    _PROFILE: _GRID,
    _FLOW: None,
    _CVD: CVDParameters(reset_every=_RESET),
}


def _evaluate(
    rows: Iterable[MicroObservation],
    *,
    selected: Mapping[FeatureKey, TradeFeatureParameters] = _SELECTED,
    cutoff: int = 10,
):
    return evaluate_trade_features_as_of(
        selected,
        rows,
        instrument=SPOT,
        feed="trade",
        start=START,
        end=_time(10),
        as_of=_time(cutoff),
    )


def test_trade_batch_selects_once_and_matches_legacy_results(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    rows = (
        _obs(_trade(2, price="11.1", quantity="1", maker=True), event=4, commit=5),
        _obs(_trade(1, price="10.2", quantity="3")),
        _obs(_trade(1, price="10.200", quantity="3"), commit=3),
    )
    calls = []

    def record_selection(*args, **kwargs):
        selection = select_trades(*args, **kwargs)
        calls.append(selection)
        return selection

    monkeypatch.setattr(feature_trades, "select_trades", record_selection)
    profile, flow, cvd = _evaluate(iter(rows))
    (selection,) = calls
    assert profile == volume_profile(
        selection,
        tick_size=_GRID.tick_size,
        ticks_per_bin=_GRID.ticks_per_bin,
        value_area_fraction=_GRID.value_area_fraction,
    )
    assert flow == trade_flow(
        rows, instrument=SPOT, feed="trade", start=START, end=_time(10), as_of=_time(10)
    )
    assert cvd == cumulative_volume_delta(selection, reset_every=_RESET)
    for result in (flow, cvd, profile):
        assert result.revision == selection.revision
        assert result.coverage == selection.coverage
        assert result.coverage.observed_ids == (1, 2)
        assert result.coverage.qualification == "partial_observed"


def test_trade_batch_propagates_late_conflict_and_empty_evidence() -> None:
    first = _obs(_trade(1), event=1, commit=2)
    conflicting = _obs(_trade(1), event=10, commit=11)
    rows = (first, conflicting)
    earlier = _evaluate(rows)
    profile, flow, cvd = _evaluate(rows, cutoff=11)
    assert isinstance(profile, VolumeProfileResult)
    assert isinstance(flow, TradeFlowResult)
    assert isinstance(cvd, CumulativeVolumeDelta)
    assert profile.profile is None and profile.quality == "conflict"
    assert flow.metrics is None
    assert cvd.points == ()
    for before, after in zip(earlier, (profile, flow, cvd), strict=True):
        assert before.coverage.observed_ids == (1,)
        assert before.coverage.conflicts == ()
        assert after.coverage.conflicts == (1,)
        assert before.revision != after.revision
    empty_profile, empty_flow, empty_cvd = _evaluate(rows, cutoff=1)
    assert isinstance(empty_profile, VolumeProfileResult)
    assert isinstance(empty_flow, TradeFlowResult)
    assert isinstance(empty_cvd, CumulativeVolumeDelta)
    assert empty_profile.profile is None and empty_profile.quality == "empty"
    assert empty_flow.metrics is None
    assert empty_cvd.points == ()
    assert empty_flow.phase == "provisional"


@pytest.mark.parametrize(
    ("selected", "message"),
    [
        ({}, "select unique features"),
        ({("orderflow.trade_flow", "01"): None}, "unknown feature version"),
        ({("orderflow.analyze_book", "1"): None}, "select trade feature definitions"),
        ({_PROFILE: None}, "invalid parameter type"),
        ({_CVD: CVDParameters(reset_every=timedelta(0))}, "positive timedelta"),
        ({_PROFILE: VolumeProfileParameters(Decimal("0.1"), True, Decimal(1))}, "positive integer"),
    ],
)
def test_trade_batch_rejects_wrong_features_and_parameters(
    selected: Mapping[FeatureKey, TradeFeatureParameters], message: str
) -> None:
    with pytest.raises(ValueError, match=message):
        _evaluate((), selected=selected)


def test_trade_batch_does_not_reuse_v1_for_a_future_catalog_version(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    future = replace(FEATURE_REGISTRY.definitions[_FLOW], version="2")
    monkeypatch.setattr(feature_trades, "FEATURE_REGISTRY", FeatureRegistry((future,)))
    with pytest.raises(ValueError, match="implemented versions"):
        _evaluate((), selected={(future.id, future.version): None})
