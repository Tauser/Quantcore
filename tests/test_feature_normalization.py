from decimal import Decimal, localcontext

import pytest

from quantcore.quantitative.feature_normalization import NORMALIZATIONS, calculate_normalization

pytestmark = pytest.mark.synthetic


@pytest.mark.parametrize(
    ("method", "values", "expected"),
    [
        ("normalization_zscore", ("3", "1"), "-1"),
        ("normalization_percentile", ("1", "2", "3", "2"), "0.5"),
        ("normalization_percentile", ("3", "1"), "0"),
        ("normalization_percentile", ("1", "3"), "1"),
        ("normalization_percentile", ("2", "2", "2"), "0.5"),
        ("normalization_min_max", ("1", "9", "3"), "0.25"),
        ("normalization_robust", ("0", "2", "4", "10"), "1.75"),
        ("normalization_relative", ("-4", "2", "-2"), "0.5"),
    ],
)
def test_versioned_formulas(method: str, values: tuple[str, ...], expected: str) -> None:
    spec = NORMALIZATIONS[method]
    assert spec.version == "1"
    assert spec.unit_rule == "dimensionless"
    assert calculate_normalization(method, tuple(map(Decimal, values))) == Decimal(expected)


@pytest.mark.parametrize(
    "method",
    (
        "normalization_zscore",
        "normalization_min_max",
        "normalization_robust",
        "normalization_relative",
    ),
)
def test_zero_scale_is_undefined(method: str) -> None:
    with pytest.raises(ValueError, match="positive population variance|nonzero scale"):
        calculate_normalization(method, (Decimal(0),) * 4)


def test_robust_scale_can_be_zero_for_a_nonconstant_window() -> None:
    with pytest.raises(ValueError, match="nonzero scale"):
        calculate_normalization("normalization_robust", (Decimal(1),) * 4 + (Decimal(9),))


@pytest.mark.parametrize("method", tuple(NORMALIZATIONS))
def test_window_requires_two_observations(method: str) -> None:
    with pytest.raises(ValueError, match="at least 2"):
        calculate_normalization(method, (Decimal(1),))


@pytest.mark.parametrize("method", tuple(NORMALIZATIONS))
@pytest.mark.parametrize("invalid", [1.0, True, Decimal("NaN"), Decimal("Infinity")])
def test_all_observations_must_be_finite_decimals(method: str, invalid: Decimal) -> None:
    with pytest.raises(ValueError, match="finite Decimal"):
        calculate_normalization(method, (Decimal(1), invalid, Decimal(3)))


def test_rolling_min_max_uses_current_and_excludes_expired_and_future_extremes() -> None:
    values = tuple(map(Decimal, (1001, 1, 9, 3, -1000)))
    method = "normalization_min_max"
    assert calculate_normalization(method, values[:3]) == Decimal("0.008")
    assert calculate_normalization(method, values[1:4]) == Decimal("0.25")
    assert calculate_normalization(method, values[2:]) == 0


def test_normalization_preserves_tiny_differences_despite_ambient_precision() -> None:
    values = tuple(
        map(Decimal, ("1000000000000000000000", "1000000000000000000002", "1000000000000000000001"))
    )
    with localcontext(prec=2):
        assert calculate_normalization("normalization_min_max", values) == Decimal("0.5")
        assert calculate_normalization("normalization_robust", values) == 0
