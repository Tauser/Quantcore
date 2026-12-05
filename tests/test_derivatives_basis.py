"""Synthetic basis units, temporal constraints and arithmetic."""

from datetime import timedelta
from decimal import Decimal

import pytest
from test_derivatives_relations import NOW, SERIES, point

from quantcore.quantitative.derivatives_basis import basis_statistics, price_basis

pytestmark = pytest.mark.synthetic


def test_basis_and_alignment():
    result = price_basis(
        SERIES,
        SERIES,
        point("105", 2),
        point("100", 1),
        as_of=NOW + timedelta(minutes=2),
        tolerance=timedelta(minutes=1),
    )
    assert (result.absolute, result.percent, result.bps) == (Decimal(5), Decimal(5), Decimal(500))
    with pytest.raises(ValueError, match="forward"):
        price_basis(
            SERIES,
            SERIES,
            point("105", 1),
            point("100", 2),
            as_of=NOW + timedelta(minutes=2),
            tolerance=timedelta(minutes=2),
        )


def test_basis_statistics_have_shared_cutoff_and_order():
    cutoff = NOW + timedelta(minutes=3)
    pairs = [
        price_basis(
            SERIES,
            SERIES,
            point(price, minute),
            point("100", minute),
            as_of=cutoff,
            tolerance=timedelta(0),
        )
        for minute, price in ((1, "101"), (2, "103"))
    ]
    stats = basis_statistics(tuple(pairs), percentile=Decimal(50))
    assert stats.mean_absolute == 2 and stats.change_absolute == 2
    assert stats.std_absolute == 1 and stats.percentile == 2
    with pytest.raises(ValueError, match="ordered"):
        basis_statistics(tuple(reversed(pairs)), percentile=Decimal(50))
    with pytest.raises(ValueError, match="matching"):
        price_basis(
            SERIES,
            SERIES.model_copy(update={"unit": "OTHER"}),
            point("1", 1),
            point("1", 1),
            as_of=NOW + timedelta(minutes=1),
            tolerance=timedelta(0),
        )
