"""Synthetic funding matching and explicit calendar cases."""

from datetime import timedelta
from decimal import Decimal

import pytest
from test_derivatives_funding import START, row

from quantcore.quantitative.derivatives_alignment import (
    annualize_funding_observations,
    indicative_annualized_rate,
    match_funding,
)

pytestmark = pytest.mark.synthetic


def test_match_latest_available_before_settlement():
    effective = START + timedelta(seconds=10)
    early = row("0.01", 1, 2, state="announced")
    early = early.model_copy(
        update={"data": early.data.model_copy(update={"effective_at": effective})}
    )
    latest = row("0.02", 3, 4, state="announced")
    latest = latest.model_copy(
        update={"data": latest.data.model_copy(update={"effective_at": effective})}
    )
    late = row("0.03", 5, 11, state="announced")
    late = late.model_copy(
        update={"data": late.data.model_copy(update={"effective_at": effective})}
    )
    settlement = row("0.025", 10, 12)
    result = match_funding(
        [early, latest, late, settlement],
        as_of=START + timedelta(seconds=20),
        effective_at=effective,
    )
    assert (result.announced_rate, result.applied_rate, result.difference) == (
        Decimal("0.02"),
        Decimal("0.025"),
        Decimal("0.005"),
    )
    with pytest.raises(ValueError, match="required"):
        match_funding(
            [early, settlement], as_of=START + timedelta(seconds=11), effective_at=effective
        )


def test_annualization_requires_explicit_positive_intervals():
    assert indicative_annualized_rate(
        Decimal("0.001"), interval=timedelta(hours=8), year=timedelta(days=365)
    ) == Decimal("1.095")
    with pytest.raises(ValueError):
        indicative_annualized_rate(
            Decimal("0.001"), interval=timedelta(0), year=timedelta(days=365)
        )


def test_variable_settlement_frequency_is_explicit_and_cutoff_qualified():
    rows = (row("0.001", 1, 2), row("0.001", 3, 4))
    result = annualize_funding_observations(
        rows,
        as_of=START + timedelta(seconds=4),
        intervals=(timedelta(hours=8), timedelta(hours=4)),
        year=timedelta(days=365),
    )
    assert [item.indicative_simple for item in result] == [Decimal("1.095"), Decimal("2.19")]
    with pytest.raises(ValueError, match="qualified"):
        annualize_funding_observations(
            rows,
            as_of=START + timedelta(seconds=3),
            intervals=(timedelta(hours=8), timedelta(hours=4)),
            year=timedelta(days=365),
        )
