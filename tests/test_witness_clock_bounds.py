"""Synthetic conditional clock intervals and precision boundaries."""

from datetime import timedelta
from decimal import Decimal, localcontext

import pytest
from test_futures_witness import _START, _clock, _observe, _oi

from quantcore.market_data.futures_sqlite import SQLiteFuturesStore
from quantcore.market_data.witness_clock_bounds import WitnessClockBounds, declared_barrier_window

pytestmark = pytest.mark.synthetic


def test_bounds_round_outward_and_are_stable_under_decimal_context(tmp_path):
    store = SQLiteFuturesStore(tmp_path / "source.sqlite")
    store.write_futures((_oi("2"),), release=lambda: _START)
    witness = _observe(store, _clock())
    with localcontext() as context:
        context.prec = 2
        bounds = WitnessClockBounds.from_declaration(
            witness,
            offset_ms=Decimal("0.0015"),
            uncertainty_ms=Decimal("0.0002"),
            drift_bound_ms=Decimal("0.0001"),
        )
    assert bounds.utc_earliest == witness.observed_at + timedelta(microseconds=1)
    assert bounds.utc_latest == witness.observed_at + timedelta(microseconds=2)
    assert WitnessClockBounds.model_validate_json(bounds.model_dump_json()) == bounds
    with pytest.raises(ValueError, match="do not match"):
        WitnessClockBounds.model_validate(bounds.model_dump() | {"utc_latest": bounds.utc_earliest})
    with pytest.raises(ValueError, match="nonnegative"):
        WitnessClockBounds.from_declaration(
            witness, offset_ms=Decimal(0), uncertainty_ms=Decimal(-1), drift_bound_ms=Decimal(0)
        )


def test_unqualified_witness_cannot_bind_bounds(tmp_path):
    store = SQLiteFuturesStore(tmp_path / "source.sqlite")
    store.write_futures((_oi("2"),), release=lambda: _START)
    with pytest.raises(ValueError, match="qualified witness"):
        WitnessClockBounds.from_declaration(
            _observe(store, _clock(healthy=False)),
            offset_ms=Decimal(0),
            uncertainty_ms=Decimal(1),
            drift_bound_ms=Decimal(0),
        )


def test_conditional_barrier_interval_is_empty_when_uncertainties_overlap():
    ms = timedelta(milliseconds=1)
    result = declared_barrier_window(
        after_read=(_START, _START + 2 * ms), before_unlock=(_START + 5 * ms, _START + 7 * ms)
    )
    assert (result.start, result.end) == (_START + 2 * ms, _START + 5 * ms)
    absent = declared_barrier_window(
        after_read=(_START, _START + 3 * ms), before_unlock=(_START + 2 * ms, _START + 4 * ms)
    )
    assert absent.start is None and absent.end is None
    equal = declared_barrier_window(
        after_read=(_START, _START + 2 * ms), before_unlock=(_START + 2 * ms, _START + 4 * ms)
    )
    assert equal.start is None and equal.end is None
    with pytest.raises(ValueError, match="ordered"):
        declared_barrier_window(after_read=(_START + ms, _START), before_unlock=(_START, _START))
