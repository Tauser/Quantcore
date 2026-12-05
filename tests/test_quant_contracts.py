"""Synthetic checks for quantitative contract boundaries and round trips."""

import json
from datetime import UTC, datetime, timedelta
from decimal import Decimal

import pytest
from pydantic import ValidationError

from quantcore.quantitative.contracts import MetricParameters, MetricResult, Sample, SeriesId

pytestmark = pytest.mark.synthetic

_END = datetime(2025, 1, 1, 14, 0, tzinfo=UTC)
_STEP = timedelta(minutes=1)


@pytest.fixture
def series() -> SeriesId:
    return SeriesId(
        venue="synthetic",
        market="synthetic-market",
        instrument="TEST/UNIT",
        source="synthetic-fixture",
        dataset="synthetic-candles",
        version="1",
        unit="UNIT/TEST",
    )


@pytest.fixture
def result(series: SeriesId) -> MetricResult:
    return MetricResult(
        metric_id="percentile",
        metric_version="1",
        series=(series,),
        window_start=_END - 2 * _STEP,
        window_end=_END,
        as_of=_END + _STEP,
        available_at=_END,
        parameters=MetricParameters(window_size=2, min_samples=2, step=_STEP, percentile="50.00"),
        quality="valid",
        value=Decimal("0.0000"),
        unit=series.unit,
        expected_count=2,
        valid_count=2,
        references=("synthetic:1", "synthetic:2"),
    )


def test_contracts_round_trip_json_and_are_immutable(result: MetricResult) -> None:
    encoded = result.model_dump_json()
    decoded = json.loads(encoded)
    assert decoded["value"] == "0.0000"
    assert decoded["parameters"]["percentile"] == "50.00"
    assert decoded["window_end"] == "2025-01-01T14:00:00Z"
    assert MetricResult.model_validate_json(encoded) == result
    with pytest.raises(ValidationError, match="frozen"):
        result.parameters.window_size = 10
    with pytest.raises(ValidationError, match="frozen"):
        result.series[0].dataset = "other"


def test_json_result_rejects_numeric_financial_value(result: MetricResult) -> None:
    payload = json.loads(result.model_dump_json())
    payload["value"] = 0
    with pytest.raises(ValidationError, match="finite decimal string or Decimal"):
        MetricResult.model_validate_json(json.dumps(payload))


def test_sample_exact_extreme_and_utc_normalization() -> None:
    sample = Sample.model_validate(
        {
            "end_at": "2025-01-01T11:00:00-03:00",
            "available_at": "2025-01-01T14:00:00.000001Z",
            "value": "-1.23400E+1000",
            "reference": "synthetic:1",
        }
    )
    assert sample.end_at == _END
    assert sample.end_at.tzinfo is UTC
    assert sample.available_at - sample.end_at == timedelta(microseconds=1)
    assert sample.value == Decimal("-1.23400E+1000")
    assert json.loads(sample.model_dump_json())["value"] == "-1.23400E+1000"


@pytest.mark.parametrize("field", SeriesId.model_fields)
def test_series_requires_every_identity_part(series: SeriesId, field: str) -> None:
    payload = series.model_dump()
    payload[field] = " "
    with pytest.raises(ValidationError, match="nonblank"):
        SeriesId.model_validate(payload)


@pytest.mark.parametrize(
    ("field", "value"),
    [
        ("value", 1),
        ("value", 1.0),
        ("value", True),
        ("value", "1_000"),
        ("value", " 0"),
        ("value", "١"),
        ("value", Decimal("Infinity")),
        ("value", Decimal("NaN")),
        ("value", None),
        ("quality", "gap"),
        ("quality", "unknown"),
        ("available_at", _END - _STEP),
        ("available_at", datetime(2025, 1, 1, 14, 0)),
        ("end_at", "2025-01-01T14:00:00.0000001Z"),
        ("reference", " "),
        ("extra", "value"),
    ],
)
def test_sample_rejects_invalid_values(field: str, value: object) -> None:
    payload: dict[str, object] = {
        "end_at": _END,
        "available_at": _END,
        "value": Decimal(0),
        "reference": "synthetic:1",
    }
    payload[field] = value
    with pytest.raises(ValidationError):
        Sample.model_validate(payload)


@pytest.mark.parametrize("quality", ["gap", "conflict", "insufficient"])
def test_sample_absence_preserves_quality(quality: str) -> None:
    sample = Sample.model_validate(
        {
            "end_at": _END,
            "available_at": _END,
            "value": None,
            "reference": "synthetic:1",
            "quality": quality,
        }
    )
    assert sample.quality == quality
    assert sample.value is None


@pytest.mark.parametrize("percentile", [Decimal(0), Decimal(100)])
def test_parameters_accept_closed_percentile_boundary(percentile: Decimal) -> None:
    settings = MetricParameters(window_size=1, min_samples=1, step=_STEP, percentile=percentile)
    assert settings.percentile == percentile


@pytest.mark.parametrize(
    ("field", "value"),
    [
        ("window_size", 0),
        ("window_size", True),
        ("min_samples", 0),
        ("min_samples", 3),
        ("min_samples", "2"),
        ("step", timedelta(0)),
        ("step", -_STEP),
        ("step", timedelta.max),
        ("step", 1),
        ("percentile", Decimal("-0.01")),
        ("percentile", Decimal("100.01")),
        ("percentile", 50),
    ],
)
def test_parameters_reject_invalid_values(field: str, value: object) -> None:
    payload: dict[str, object] = {"window_size": 2, "min_samples": 2, "step": _STEP}
    payload[field] = value
    with pytest.raises(ValidationError):
        MetricParameters.model_validate(payload)


@pytest.mark.parametrize(
    ("field", "value"),
    [
        ("metric_version", " "),
        ("series", ()),
        ("window_start", _END),
        ("window_end", _END + 2 * _STEP),
        ("available_at", _END + 2 * _STEP),
        ("available_at", _END - _STEP),
        ("available_at", None),
        ("expected_count", 0),
        ("expected_count", 3),
        ("window_start", _END - _STEP),
        ("valid_count", -1),
        ("valid_count", 1),
        ("valid_count", 3),
        ("references", ()),
        ("references", (" ",)),
        ("quality", "domain"),
        ("value", None),
        ("value", 0),
    ],
)
def test_result_rejects_invalid_causality_coverage_and_quality(
    result: MetricResult, field: str, value: object
) -> None:
    payload = result.model_dump()
    payload[field] = value
    with pytest.raises(ValidationError):
        MetricResult.model_validate(payload)


@pytest.mark.parametrize(
    "quality", ["warm_up", "insufficient", "gap", "conflict", "domain", "unavailable"]
)
def test_result_missing_value_preserves_quality(result: MetricResult, quality: str) -> None:
    payload = result.model_dump()
    payload.update(quality=quality, value=None, available_at=None, valid_count=0, references=())
    missing = MetricResult.model_validate(payload)
    assert missing.quality == quality
    assert missing.value is None
    assert missing.available_at is None
