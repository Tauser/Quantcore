"""Synthetic hand calculations and invariants for v1 scalar metrics."""

from dataclasses import FrozenInstanceError
from decimal import ROUND_FLOOR, Decimal, localcontext

import pytest
from hypothesis import given
from hypothesis import strategies as st

from quantcore.quantitative.metrics import REGISTRY, calculate, get_metric

pytestmark = pytest.mark.synthetic
D = Decimal


def series(*values: int | str) -> tuple[Decimal, ...]:
    return tuple(map(D, values))


@pytest.mark.parametrize(
    ("metric", "expected"),
    [
        ("sum", "8"),
        ("mean", "2"),
        ("min", "-1"),
        ("max", "5"),
        ("median", "2"),
        ("variance_population", "5"),
        ("variance_sample", "6.6666666666666666666666666666666666666666666666667"),
        ("std_population", "2.2360679774997896964091736687312762354406183596115"),
        ("std_sample", "2.5819888974716112567861769331882664072219478035277"),
        ("zscore", "1.3416407864998738178455042012387657412643710157669"),
    ],
)
def test_location_and_dispersion(metric: str, expected: str) -> None:
    assert calculate(metric, series(-1, 1, 3, 5)) == D(expected)


@pytest.mark.parametrize(
    ("p", "expected"), [(0, "-4"), (25, "-1"), (50, "2"), (75, "4.25"), (100, "5")]
)
def test_r7_interpolates_sorted_values(p: int, expected: str) -> None:
    assert calculate("percentile", series(5, -4, 4, 0), percentile=D(p)) == D(expected)


def test_weighted_mean_drops_zero_weight_and_can_use_fractional_weights() -> None:
    assert calculate("weighted_mean", series(100, -2, 6), other=series(0, ".25", ".75")) == 4


def test_positive_price_return_conventions() -> None:
    prices = series(25, 100, 50)
    assert calculate("simple_return", prices) == D("-0.5")
    assert calculate("cumulative_return", prices) == 1
    assert calculate("log_return", prices) == D(
        "-0.69314718055994530941723212145817656807550013436026"
    )
    for metric in ("simple_return", "log_return", "cumulative_return"):
        assert calculate(metric, series(1, 1)) == 0


def test_tiny_log_return_survives_ratio_cancellation() -> None:
    above_one = "1." + "0" * 119 + "1"
    assert calculate("log_return", series("1", above_one)) == D("1e-120")
    assert calculate("log_return", series(above_one, "1")) == D("-1e-120")


def test_covariance_denominators_and_perfect_correlations() -> None:
    x, y = series(2, 3, 4), series(12, 6, 0)
    assert calculate("covariance_sample", x, other=y) == -6
    assert calculate("covariance_population", x, other=y) == -4
    assert calculate("covariance_population", series(8), other=series(9)) == 0
    for metric in ("pearson", "spearman"):
        assert calculate(metric, x, other=x) == 1
        assert calculate(metric, x, other=y) == -1


def test_spearman_average_ties_and_pearson_zero_covariance() -> None:
    # Average ranks are (1.5, 1.5, 3, 4) and (4, 3, 2, 1).
    expected = D("-0.94868329805051379959966806332981556011586654179757")
    assert calculate("spearman", series(4, 4, 12, 20), other=series(9, 8, 1, -8)) == expected
    assert calculate("pearson", series(-1, 0, 1), other=series(1, 0, 1)) == 0


@pytest.mark.parametrize("metric", ["zscore", "spearman", "pearson"])
def test_constant_nonidentifiability(metric: str) -> None:
    with pytest.raises(ValueError):
        calculate(metric, series(9, 9), other=series(1, 2) if metric != "zscore" else None)


@pytest.mark.parametrize(
    ("metric", "values", "other", "p"),
    [
        ("sum", (), None, None),
        ("variance_sample", series(1), None, None),
        ("median", series(1), None, D(50)),
        ("percentile", series(1), None, None),
        ("percentile", series(1), None, D("100.01")),
        ("percentile", series(1), None, D("-0.01")),
        ("sum", series(1), series(1), None),
        ("pearson", series(1, 2), series(1), None),
        ("weighted_mean", series(1, 2), None, None),
        ("weighted_mean", series(1, 2), series(0, 0), None),
        ("weighted_mean", series(1, 2), series(-1, 2), None),
        ("weighted_mean", series(1, 2), series(1, "Infinity"), None),
        ("simple_return", series(0, 1), None, None),
        ("log_return", series(1, -2), None, None),
        ("cumulative_return", series(1, 0, 2), None, None),
    ],
)
def test_invalid_domain_or_call(
    metric: str, values: tuple[Decimal, ...], other: tuple[Decimal, ...] | None, p: Decimal | None
) -> None:
    with pytest.raises(ValueError):
        calculate(metric, values, other=other, percentile=p)


@pytest.mark.parametrize(
    "value", [True, 1, 1.25, D("NaN"), D("-Infinity"), D("1e4097"), D("1e-4097"), D("9" * 257)]
)
def test_rejects_invalid_inputs_before_calculation(value: object) -> None:
    with pytest.raises(ValueError):
        calculate("sum", (value,))  # type: ignore[arg-type]


def test_extremes_preserve_offset_unit_variance_and_exact_cancellation() -> None:
    with localcontext() as ctx:
        ctx.prec = 3
        ctx.rounding = ROUND_FLOOR
        assert calculate("sum", series("1e4096", 1, "-1e4096")) == 1
        assert calculate("sum", series("1e-4096", "1e-4096")) == D("2e-4096")
        assert calculate("mean", series(1, 2, 4)) == D("2." + "3" * 49)
        offset = "1" + "0" * 89
        assert calculate("std_population", series(offset + "0", offset + "2")) == 1
        assert calculate("std_population", series("0e-999999999", 0)) == 0


@given(st.lists(st.integers(-10000, 10000), min_size=2, max_size=30), st.integers(-1000, 1000))
def test_location_shift_dispersion_invariance_and_bounds(values: list[int], shift: int) -> None:
    data = series(*values)
    moved = tuple(D(x + shift) for x in values)
    assert calculate("variance_population", moved) == calculate("variance_population", data)
    assert calculate("covariance_population", data, other=data) == calculate(
        "variance_population", data
    )
    assert calculate("sum", moved) == calculate("sum", data) + shift * len(values)
    assert min(data) <= calculate("median", data) <= max(data)
    assert calculate("median", data) == calculate("percentile", data, percentile=D(50))


def test_metadata_is_immutable_and_unknown_metric_is_explicit() -> None:
    assert len(REGISTRY) == 19
    for key, spec in REGISTRY.items():
        assert get_metric(key) is spec
        assert spec.id == key and spec.version == "1"
        assert spec.formula and spec.quality and spec.method
    assert get_metric("weighted_mean").inputs == ("values", "weights")
    assert get_metric("percentile").requires_percentile
    with pytest.raises(FrozenInstanceError):
        get_metric("sum").unit_rule = "changed"  # type: ignore[misc]
    with pytest.raises(KeyError):
        calculate("missing", series(1))
