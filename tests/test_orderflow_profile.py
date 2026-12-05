"""Synthetic price ladders for the observed volume profile."""

from datetime import UTC, datetime, timedelta
from decimal import Decimal as D
from decimal import localcontext

import pytest

from quantcore.domain.microstructure import MicroInstrument, MicroObservation
from quantcore.quantitative.orderflow_profile import volume_profile
from quantcore.quantitative.orderflow_trades import select_trades

pytestmark = pytest.mark.synthetic
_START = datetime(2026, 1, 1, tzinfo=UTC)
_INSTRUMENT = MicroInstrument(market="spot", symbol="TESTUSD", base_asset="TEST", quote_asset="USD")


def _row(identifier, price, size, *, sell=False, receipt=1):
    return MicroObservation.model_validate(
        {
            "instrument": _INSTRUMENT,
            "provenance": {
                "transport": "rest",
                "resource": "synthetic",
                "coverage": "order_book_trades",
                "event_at": _START,
                "received_at": _START,
                "processed_at": _START,
                "precommit_at": _START,
                "committed_at": _START + timedelta(seconds=receipt),
                "quality": "qualified",
            },
            "data": {
                "kind": "trade",
                "trade_id": identifier,
                "price": price,
                "quantity": size,
                "buyer_is_maker": sell,
            },
        }
    )


def _selection(*rows, as_of=10):
    return select_trades(
        rows,
        instrument=_INSTRUMENT,
        feed="trade",
        start=_START,
        end=_START + timedelta(seconds=10),
        as_of=_START + timedelta(seconds=as_of),
    )


def test_bins_aggressor_deltas_poc_and_area_expansion() -> None:
    selection = _selection(
        _row(1, "9.25", "2"),
        _row(3, "10.00", "1"),
        _row(4, "10.75", "3", sell=True),
        _row(5, "11", "2", sell=True),
        _row(6, "12.75", "2"),
    )
    with localcontext() as context:
        context.prec = 2
        result = volume_profile(selection, tick_size=D("0.25"), ticks_per_bin=4)
    assert result.quality == "observed" and result.revision == selection.revision
    assert result.coverage == selection.coverage and result.coverage.missing_ids == 1
    profile = result.profile
    assert (profile.poc, profile.val, profile.vah) == (10, 9, 12)
    assert (profile.value_area_base, profile.total_base, profile.total_quote) == (
        8,
        10,
        D("108.25"),
    )
    assert len(profile.bins) == 4
    assert [
        (b.lower, b.upper, b.total_base, b.delta_base, b.total_quote, b.delta_quote)
        for b in profile.bins
    ] == [
        (9, 10, 2, 2, D("18.5"), D("18.5")),
        (10, 11, 4, -2, D("42.25"), D("-22.25")),
        (11, 12, 2, -2, 22, -22),
        (12, 13, 2, 2, D("25.5"), D("25.5")),
    ]
    # At exactly six units, expansion stops after the lower-priced tied neighbor.
    area = volume_profile(
        selection, tick_size=D("0.25"), ticks_per_bin=4, value_area_fraction=D("0.60")
    ).profile
    assert (area.val, area.vah, area.value_area_base) == (9, 11, 6)


def test_sparse_ladder_both_poc_tie_and_larger_right_neighbor() -> None:
    far = "10000000000000000000000000000"
    selection = _selection(_row(1, "10", "1"), _row(2, "20", "4"), _row(3, far, "4"))
    profile = volume_profile(selection, tick_size=D(1)).profile
    assert len(profile.bins) == 3
    assert (profile.poc, profile.val, profile.vah, profile.value_area_base) == (
        20,
        20,
        int(far) + 1,
        8,
    )
    all_bins = volume_profile(selection, tick_size=D(1), value_area_fraction=D(1)).profile
    assert all_bins.val == 10 and all_bins.value_area_base == all_bins.total_base == 9
    only_poc = volume_profile(selection, tick_size=D(1), value_area_fraction=D("0.1")).profile
    assert (only_poc.val, only_poc.vah, only_poc.value_area_base) == (20, 21, 4)


def test_off_tick_late_and_conflict_have_distinct_outcomes() -> None:
    base = _row(3, "12", "1")
    off_tick = _row(4, "13.05", "3", receipt=12)
    conflicting = _row(3, "14", "1", receipt=15)
    provisional = volume_profile(_selection(base, off_tick, as_of=5), tick_size=D("0.1"))
    assert provisional.phase == "provisional" and provisional.profile.poc == 12
    closed = volume_profile(_selection(base, off_tick), tick_size=D("0.1"))
    assert closed.phase == "closed" and closed.profile == provisional.profile
    invalid = volume_profile(_selection(base, off_tick, as_of=12), tick_size=D("0.1"))
    assert (
        invalid.quality == "off_tick" and invalid.off_tick_ids == (4,) and invalid.profile is None
    )
    assert invalid.revision != closed.revision
    conflict = volume_profile(_selection(base, off_tick, conflicting, as_of=15), tick_size=D("0.1"))
    assert conflict.quality == "conflict" and conflict.coverage.conflicts == (3,)
    assert conflict.profile is None
    empty = volume_profile(_selection(), tick_size=D("0.1"))
    assert empty.quality == "empty" and empty.profile is None


@pytest.mark.parametrize(
    ("tick", "ticks", "fraction"),
    [
        (D(0), 1, D(1)),
        (D(1), 0, D(1)),
        (D(1), True, D(1)),
        (0.5, 1, D(1)),
        (D(1), 2, D(0)),
        (D(1), 1, D("1.01")),
        (D(1), 1, D("NaN")),
    ],
)
def test_invalid_parameters_even_without_observations(tick, ticks, fraction) -> None:
    with pytest.raises(ValueError):
        volume_profile(
            _selection(), tick_size=tick, ticks_per_bin=ticks, value_area_fraction=fraction
        )
