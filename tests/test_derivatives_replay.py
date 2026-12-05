"""Synthetic incremental and batch replay invariants."""

from datetime import timedelta
from decimal import Decimal

import pytest
from test_derivatives_funding import row as funding_row
from test_derivatives_oi import START, row
from test_derivatives_ratios import ratio as ratio_row

from quantcore.quantitative.derivatives_funding import funding_metrics
from quantcore.quantitative.derivatives_oi import open_interest_metrics
from quantcore.quantitative.derivatives_ratios import ratio_metrics
from quantcore.quantitative.derivatives_replay import DerivativesReplay, replay_batch

pytestmark = pytest.mark.synthetic


def test_batch_and_incremental_match_and_rejected_update_does_not_mutate():
    rows = [row("2", 1, 2), row("4", 3, 4), row("8", 5, 6)]
    updates = [(item, item.committed_at) for item in rows]
    engine = DerivativesReplay("open_interest", percentile=Decimal(50))
    results = [engine.advance(item, as_of=cutoff) for item, cutoff in updates]
    assert results == list(replay_batch("open_interest", updates, percentile=Decimal(50)))
    assert results == [
        open_interest_metrics(rows[: index + 1], as_of=cutoff, percentile=Decimal(50))
        for index, (_, cutoff) in enumerate(updates)
    ]
    with pytest.raises(ValueError, match="committed"):
        engine.advance(row("9", 7, 9), as_of=START + timedelta(seconds=8))
    with pytest.raises(ValueError, match="backwards"):
        engine.advance(rows[-1], as_of=START + timedelta(seconds=2))
    final = engine.advance(row("10", 7, 8), as_of=START + timedelta(seconds=8))
    assert final.observations == 4 and final.base_quantity == 10


@pytest.mark.parametrize(
    ("family", "factory"),
    [("funding", funding_row), ("long_short", ratio_row)],
)
def test_funding_and_population_batch_match_incremental(family, factory):
    rows = (factory("1", 1, 2), factory("2", 3, 4), factory("3", 5, 6))
    updates = tuple((item, item.committed_at) for item in rows)
    engine = DerivativesReplay(family, percentile=Decimal(50))
    results = [engine.advance(item, as_of=cutoff) for item, cutoff in updates]
    assert results == list(replay_batch(family, updates, percentile=Decimal(50)))
    calculate = funding_metrics if family == "funding" else ratio_metrics
    assert results == [
        calculate(rows[: index + 1], as_of=cutoff, percentile=Decimal(50))
        for index, (_, cutoff) in enumerate(updates)
    ]
    with pytest.raises(ValueError, match="conflicting"):
        engine.advance(factory("9", 5, 7), as_of=START + timedelta(seconds=7))
