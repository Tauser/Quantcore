"""Synthetic causal pairing and correlation reference cases."""

from datetime import UTC, datetime, timedelta
from decimal import Decimal

import pytest

from quantcore.quantitative.contracts import Sample, SeriesId
from quantcore.quantitative.derivatives_relations import correlate_aligned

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
    with pytest.raises(ValueError, match="unavailable"):
        correlate_aligned(
            SERIES,
            SERIES,
            ((point("1", 1, NOW + timedelta(minutes=4)), point("2", 1)),),
            as_of=NOW + timedelta(minutes=3),
            tolerance=timedelta(0),
        )
