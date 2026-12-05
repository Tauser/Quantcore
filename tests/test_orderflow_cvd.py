"""Synthetic independent pointwise CVD and causal-reset cases."""

from datetime import timedelta
from decimal import Decimal

import pytest
from test_orderflow_trades import SPOT, START, _obs, _time, _trade

from quantcore.quantitative.orderflow_cvd import CumulativeVolumeDelta, cumulative_volume_delta
from quantcore.quantitative.orderflow_trades import select_trades

pytestmark = pytest.mark.synthetic


def _selection(*rows, as_of=10):
    return select_trades(
        rows, instrument=SPOT, feed="trade", start=START, end=_time(10), as_of=_time(as_of)
    )


def test_reset_at_anchor_and_boundary_with_no_empty_points():
    rows = (
        _obs(_trade(1, "10", "3"), event=0, commit=1),
        _obs(_trade(2, "20", "1", maker=True), event=1, commit=2),
        _obs(_trade(3, "15", "2", maker=True), event=6, commit=7),
        _obs(_trade(4, "11", "1"), event=9, commit=10),
    )
    selection = _selection(*rows)
    result = cumulative_volume_delta(selection, reset_every=timedelta(seconds=3))
    assert [(point.reset_at, point.base, point.quote) for point in result.points] == [
        (_time(0), Decimal(3), Decimal(30)),
        (_time(0), Decimal(2), Decimal(10)),
        (_time(6), Decimal(-2), Decimal(-30)),
        (_time(9), Decimal(1), Decimal(11)),
    ]
    single = cumulative_volume_delta(selection)
    assert single.points[-1].base == 1
    assert single.points[-1].quote == -9
    assert CumulativeVolumeDelta.model_validate_json(result.model_dump_json()) == result


def test_late_arrival_revises_prefix_but_first_cut_and_reset_keep_separate_evidence():
    first = _obs(_trade(1, "10", "3"), event=0, commit=8)
    second = _obs(_trade(2, "20", "1", maker=True), event=1, commit=2)
    after_reset = _obs(_trade(3, "15", "2"), event=6, commit=7)
    cadence = timedelta(seconds=5)
    original = cumulative_volume_delta(
        _selection(first, second, after_reset, as_of=7), reset_every=cadence
    )
    revised = cumulative_volume_delta(
        _selection(after_reset, second, first, as_of=8), reset_every=cadence
    )
    assert original.points[0].base == -1
    assert revised.points[1].base == 2
    assert revised.points[1].available_at == _time(8)
    assert original.points[-1] == revised.points[-1]
    assert original.revision != revised.revision
    assert original.phase == revised.phase == "provisional"


def test_conflict_and_empty_window_have_no_points():
    first = _obs(_trade(1, "10", "3"), event=0, commit=1)
    conflict = _obs(_trade(1, "11", "3"), event=0, commit=2)
    assert cumulative_volume_delta(_selection(first, conflict)).points == ()
    assert cumulative_volume_delta(_selection()).points == ()
    with pytest.raises(ValueError, match="positive timedelta"):
        cumulative_volume_delta(_selection(first), reset_every=timedelta(0))
