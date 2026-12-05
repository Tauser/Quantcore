from datetime import UTC, datetime, timedelta
from decimal import Decimal

import pytest

from quantcore.quantitative.contracts import MetricParameters, Sample, SeriesId
from quantcore.quantitative.rolling import RollingWindow, evaluate_batch

pytestmark = pytest.mark.synthetic

_START = datetime(2026, 1, 1, tzinfo=UTC)
_STEP = timedelta(minutes=1)
_SERIES = SeriesId(
    venue="fixture",
    market="fixture",
    instrument="A",
    source="test",
    dataset="samples",
    version="1",
    unit="X",
)


def sample(index, value, *, delay=0, quality="valid"):
    end = _START + index * _STEP
    return Sample(
        end_at=end,
        available_at=end + delay * _STEP,
        value=Decimal(value) if value is not None else None,
        reference=f"sample:{index}",
        quality=quality,
    )


def test_bounded_window_matches_independent_means_in_batch_and_live():
    params = MetricParameters(window_size=3, min_samples=2, step=_STEP)
    window = RollingWindow("mean", (_SERIES,), params)
    samples = [sample(index, str(value)) for index, value in enumerate([2, 4, 9, 5, -2], 1)]
    results = [window.advance(row, as_of=row.end_at) for row in samples]
    assert results == list(
        evaluate_batch("mean", (_SERIES,), params, ((row, None, row.end_at) for row in samples))
    )
    assert [result.value for result in results] == [
        None,
        Decimal("3"),
        Decimal("5"),
        Decimal("6"),
        Decimal("4"),
    ]
    assert [result.valid_count for result in results] == [1, 2, 3, 3, 3]
    assert results[0].quality == "warm_up"
    assert results[-1].references == ("sample:3", "sample:4", "sample:5")
    assert results[-1].window_start == samples[1].end_at
    assert results[-1].window_end == samples[-1].end_at


def test_late_availability_omits_future_evidence_and_gaps_expire():
    window = RollingWindow(
        "sum", (_SERIES,), MetricParameters(window_size=2, min_samples=1, step=_STEP)
    )
    delayed = sample(1, "2", delay=2)
    early = window.advance(delayed, as_of=_START + _STEP)
    assert (early.quality, early.value, early.valid_count, early.references) == (
        "unavailable",
        None,
        0,
        (),
    )
    assert window.advance(delayed, as_of=delayed.available_at).value == Decimal("2")
    gap = sample(4, "3")
    assert window.advance(gap, as_of=gap.end_at).quality == "gap"
    recovered = sample(5, "4")
    result = window.advance(recovered, as_of=recovered.end_at)
    assert (result.quality, result.value) == ("valid", Decimal("7"))
    assert window.advance(recovered, as_of=recovered.end_at) == result
    with pytest.raises(ValueError, match="duplicate"):
        window.advance(sample(5, "5"), as_of=recovered.end_at)
    with pytest.raises(ValueError, match="event order"):
        window.advance(gap, as_of=recovered.end_at)
    with pytest.raises(ValueError, match="cutoff"):
        window.advance(sample(6, "6"), as_of=recovered.end_at)
    assert window.advance(recovered, as_of=recovered.end_at) == result


@pytest.mark.parametrize("indices", [(1, 3), (3,)])
def test_hidden_input_matches_absent_input_before_its_release(indices):
    params = MetricParameters(window_size=3, min_samples=2, step=_STEP)
    online = RollingWindow("sum", (_SERIES,), params)
    replay = RollingWindow("sum", (_SERIES,), params)
    delayed = sample(2, None, delay=8, quality="conflict")
    for index in sorted((*indices, 2)):
        row = delayed if index == 2 else sample(index, "1")
        replay_result = replay.advance(row, as_of=row.end_at)
        if index != 2:
            assert online.advance(row, as_of=row.end_at) == replay_result
    assert replay_result.quality == ("gap" if len(indices) == 2 else "warm_up")
    final = sample(3, "1")
    assert replay.advance(final, as_of=delayed.available_at).quality == "conflict"
    with pytest.raises(ValueError, match="cutoff cannot move backwards"):
        replay.advance(final, as_of=final.end_at)


@pytest.mark.parametrize("quality", ["conflict", "gap", "insufficient"])
def test_negative_quality_is_preserved_without_imputation(quality):
    window = RollingWindow(
        "sum", (_SERIES,), MetricParameters(window_size=1, min_samples=1, step=_STEP)
    )
    missing = sample(1, None, quality=quality)
    result = window.advance(missing, as_of=missing.end_at)
    assert (result.quality, result.value, result.valid_count) == (quality, None, 0)


def test_paired_formula_reports_domain_and_requires_aligned_inputs():
    right = _SERIES.model_copy(update={"instrument": "B", "unit": "Y"})
    window = RollingWindow(
        "pearson", (_SERIES, right), MetricParameters(window_size=2, min_samples=2, step=_STEP)
    )
    first = sample(1, "2")
    second = sample(2, "2")
    with pytest.raises(ValueError, match="same interval"):
        window.advance(first, as_of=first.end_at, other=second)
    assert window.advance(first, as_of=first.end_at, other=first).quality == "warm_up"
    result = window.advance(second, as_of=second.end_at, other=sample(2, "4"))
    assert (result.quality, result.value, result.unit) == ("domain", None, "1")
