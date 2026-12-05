"""Synthetic population separation and point-in-time ratio calculations."""

from datetime import timedelta
from decimal import Decimal

import pytest
from test_derivatives_oi import START, row

from quantcore.domain.futures import FuturesObservation
from quantcore.quantitative.derivatives_ratios import compare_populations, ratio_metrics

pytestmark = pytest.mark.synthetic


def ratio(value, second, receipt, population="global_accounts"):
    original = row("1", second, receipt).model_dump()
    original["data"] = {
        "kind": "long_short",
        "population": population,
        "period": "5m",
        "ratio": value,
        "long_fraction": "0.6",
        "short_fraction": "0.4",
    }
    return FuturesObservation.model_validate(original)


def test_ratio_cutoff_and_population():
    result = ratio_metrics(
        [ratio("1", 1, 2), ratio("2", 3, 4), ratio("9", 5, 10)],
        as_of=START + timedelta(seconds=4),
        percentile=Decimal(50),
    )
    assert (result.ratio, result.delta, result.delta_percent, result.mean) == (
        2,
        1,
        100,
        Decimal("1.5"),
    )
    assert result.fraction_difference == Decimal("0.2")
    with pytest.raises(ValueError, match="populations"):
        ratio_metrics(
            [ratio("1", 1, 2), ratio("2", 3, 4, "top_positions")],
            as_of=START + timedelta(seconds=5),
            percentile=Decimal(50),
        )
    with pytest.raises(ValueError, match="conflicting"):
        ratio_metrics(
            [ratio("1", 1, 2), ratio("2", 1, 3)],
            as_of=START + timedelta(seconds=5),
            percentile=Decimal(50),
        )


def test_population_difference_requires_same_event_and_cutoff():
    cutoff = START + timedelta(seconds=5)
    first = ratio_metrics([ratio("1", 1, 2)], as_of=cutoff, percentile=Decimal(50))
    second = ratio_metrics(
        [ratio("2", 1, 2, "top_positions")], as_of=cutoff, percentile=Decimal(50)
    )
    assert compare_populations(first, second).ratio_difference == -1
    with pytest.raises(ValueError, match="comparison"):
        compare_populations(first, first)
