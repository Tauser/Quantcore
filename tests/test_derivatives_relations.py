"""Synthetic causal pairing and correlation reference cases."""

from datetime import UTC, datetime, timedelta
from decimal import Decimal

import pytest

from quantcore.quantitative.contracts import Sample, SeriesId
from quantcore.quantitative.derivatives_relations import correlate_aligned, relative_series_metrics

pytestmark = pytest.mark.synthetic
NOW = datetime(2026, 1, 1, tzinfo=UTC)
SERIES = SeriesId(
    venue="test",
    market="test",
    instrument="test",
    source="test",
    dataset="test",
    version="1",
    unit="base",
)


def point(value, minute, available=None):
    end = NOW + timedelta(minutes=minute)
    return Sample(
        end_at=end, available_at=available or end, value=Decimal(value), reference=str(minute)
    )


def test_covariance_and_causal_alignment():
    pairs = ((point("1", 1), point("2", 1)), (point("2", 2), point("4", 2)))
    result = correlate_aligned(
        SERIES, SERIES, pairs, as_of=NOW + timedelta(minutes=3), tolerance=timedelta(0)
    )
    assert result.pearson == 1 and result.covariance_population == Decimal("0.5")
    with pytest.raises(ValueError, match="forward"):
        correlate_aligned(
            SERIES,
            SERIES,
            ((point("1", 1), point("2", 2)),),
            as_of=NOW + timedelta(minutes=3),
            tolerance=timedelta(minutes=2),
        )


def test_relative_series_returns_ratio_and_zero_denominator():
    cutoff = NOW + timedelta(minutes=3)
    pairs = ((point("10", 1), point("20", 1)), (point("15", 2), point("25", 2)))
    result = relative_series_metrics(SERIES, SERIES, pairs, as_of=cutoff, tolerance=timedelta(0))
    assert result.left_return == Decimal("0.5")
    assert result.right_return == Decimal("0.25")
    assert result.return_difference == Decimal("0.25")
    assert result.latest_ratio == Decimal("0.6")
    with pytest.raises(ValueError, match="matching"):
        relative_series_metrics(
            SERIES,
            SERIES.model_copy(update={"unit": "other"}),
            pairs,
            as_of=cutoff,
            tolerance=timedelta(0),
        )
    with pytest.raises(ValueError, match="unavailable"):
        correlate_aligned(
            SERIES,
            SERIES,
            ((point("1", 1, NOW + timedelta(minutes=4)), point("2", 1)),),
            as_of=NOW + timedelta(minutes=3),
            tolerance=timedelta(0),
        )
