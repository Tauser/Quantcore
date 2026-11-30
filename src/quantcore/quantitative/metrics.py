"""Version 1 statistics on complete, ordered windows with no I/O.

Finite Decimal inputs have at most 256 coefficient digits and nonzero adjusted
exponents in [-4096, 4096]. Rational arithmetic is exact. Terminating results
are serialized losslessly; periodic results are rounded to 50 significant
digits, half even. Irrational roots and logarithms use 30 extra guard digits.
"""

from collections.abc import Mapping
from dataclasses import dataclass
from decimal import ROUND_HALF_EVEN, Context, Decimal, localcontext
from fractions import Fraction
from math import isqrt
from types import MappingProxyType

PRECISION = 50
_GUARD = 30
_ZERO = Fraction(0)
type _Series = tuple[Fraction, ...]


@dataclass(frozen=True, slots=True)
class MetricSpec:
    id: str
    family: str
    formula: str
    unit_rule: str = "same"
    min_samples: int = 1
    inputs: tuple[str, ...] = ("values",)
    parameters: tuple[str, ...] = ()
    version: str = "1"
    quality: str = "Complete, finite, aligned observations; no imputation."
    method: str = "Exact rational intermediates; Decimal output."

    @property
    def requires_other(self) -> bool:
        return len(self.inputs) == 2

    @property
    def requires_percentile(self) -> bool:
        return "percentile" in self.parameters


_PAIRED = ("values", "other")
_SPECS = (
    MetricSpec("sum", "location", "sum(x)"),
    MetricSpec("mean", "location", "sum(x)/n"),
    MetricSpec("weighted_mean", "location", "sum(w*x)/sum(w), w>=0", inputs=("values", "weights")),
    MetricSpec("min", "order", "x_sorted[0]"),
    MetricSpec("max", "order", "x_sorted[n-1]"),
    MetricSpec("median", "order", "R7 percentile at 50"),
    MetricSpec("percentile", "order", "R7: interpolate at (n-1)*p/100", parameters=("percentile",)),
    MetricSpec("variance_population", "dispersion", "sum((x-mean(x))^2)/n", "squared"),
    MetricSpec("variance_sample", "dispersion", "sum((x-mean(x))^2)/(n-1)", "squared", 2),
    MetricSpec("std_population", "dispersion", "sqrt(variance_population)"),
    MetricSpec("std_sample", "dispersion", "sqrt(variance_sample)", min_samples=2),
    MetricSpec("zscore", "dispersion", "(x[-1]-mean(x))/std_population", "dimensionless", 2),
    MetricSpec("simple_return", "returns", "(x[-1]-x[-2])/x[-2]", "dimensionless", 2),
    MetricSpec("log_return", "returns", "ln(x[-1]/x[-2])", "dimensionless", 2),
    MetricSpec("cumulative_return", "returns", "(x[-1]-x[0])/x[0]", "dimensionless", 2),
    MetricSpec("covariance_population", "association", "sum(dx*dy)/n", "product", 1, _PAIRED),
    MetricSpec("covariance_sample", "association", "sum(dx*dy)/(n-1)", "product", 2, _PAIRED),
    MetricSpec(
        "pearson",
        "association",
        "sum(dx*dy)/sqrt(sum(dx^2)*sum(dy^2))",
        "dimensionless",
        2,
        _PAIRED,
    ),
    MetricSpec(
        "spearman", "association", "Pearson of average tied ranks", "dimensionless", 2, _PAIRED
    ),
)
REGISTRY: Mapping[str, MetricSpec] = MappingProxyType({spec.id: spec for spec in _SPECS})


def get_metric(metric: str) -> MetricSpec:
    return REGISTRY[metric]


def _fraction(value: Decimal) -> Fraction:
    if not isinstance(value, Decimal) or not value.is_finite():
        raise ValueError("Expected a finite Decimal")
    if len(value.as_tuple().digits) > 256 or (value and abs(value.adjusted()) > 4096):
        raise ValueError("Input outside v1 Decimal magnitude or precision limits")
    return Fraction(value) if value else _ZERO


def _decimal(value: Fraction) -> Decimal:
    """Preserve all digits of finite expansions, including widely separated scales."""
    denominator = value.denominator
    if denominator == 1:
        return Decimal(value.numerator)
    twos = (denominator & -denominator).bit_length() - 1
    remainder = denominator >> twos
    fives = 0
    while remainder % 5 == 0:
        remainder //= 5
        fives += 1
    if remainder != 1:
        with localcontext(Context(prec=PRECISION, rounding=ROUND_HALF_EVEN)):
            return Decimal(value.numerator) / Decimal(denominator)
    scale = max(twos, fives)
    coefficient = value.numerator * 2 ** (scale - twos) * 5 ** (scale - fives)
    parts = Decimal(coefficient).as_tuple()
    return Decimal((parts.sign, parts.digits, -scale))


def _root(value: Fraction, *, negative: bool = False) -> Decimal:
    numerator, denominator = isqrt(value.numerator), isqrt(value.denominator)
    if numerator * numerator == value.numerator and denominator * denominator == value.denominator:
        result = _decimal(Fraction(numerator, denominator))
    else:
        with localcontext(Context(prec=PRECISION + _GUARD, rounding=ROUND_HALF_EVEN)) as ctx:
            result = (Decimal(value.numerator) / Decimal(value.denominator)).sqrt()
            ctx.prec = PRECISION
            result = +result
    return result.copy_negate() if negative else result


def _log(value: Fraction) -> Decimal:
    if value == 1:
        return Decimal(0)
    # Preserve relative precision of ln(1+delta) when the ratio is close to one.
    gap = abs(value.numerator - value.denominator)
    cancellation = max(0, Decimal(value.denominator).adjusted() - Decimal(gap).adjusted() + 1)
    with localcontext(Context(prec=PRECISION + _GUARD + cancellation, rounding=ROUND_HALF_EVEN)):
        ratio = Decimal(value.numerator) / Decimal(value.denominator)
        result = ratio.ln()
    with localcontext(Context(prec=PRECISION, rounding=ROUND_HALF_EVEN)):
        return +result


def _percentile(values: _Series, p: Fraction) -> Decimal:
    ordered = sorted(values)
    index = (len(ordered) - 1) * p / 100
    lower = int(index)
    if index == lower:
        return _decimal(ordered[lower])
    return _decimal(ordered[lower] + (index - lower) * (ordered[lower + 1] - ordered[lower]))


def _center(values: _Series) -> _Series:
    mean = sum(values, _ZERO) / len(values)
    return tuple(value - mean for value in values)


def _dot(left: _Series, right: _Series) -> Fraction:
    return sum((x * y for x, y in zip(left, right, strict=True)), _ZERO)


def _ranks(values: _Series) -> _Series:
    indices = sorted(range(len(values)), key=values.__getitem__)
    ranks = [_ZERO] * len(values)
    start = 0
    while start < len(values):
        stop = start + 1
        while stop < len(values) and values[indices[start]] == values[indices[stop]]:
            stop += 1
        midrank = Fraction(start + 1 + stop, 2)
        for index in indices[start:stop]:
            ranks[index] = midrank
        start = stop
    return tuple(ranks)


def _association(metric: str, left: _Series, right: _Series) -> Decimal:
    if metric == "spearman":
        left, right = _ranks(left), _ranks(right)
    dx, dy = _center(left), _center(right)
    cross = _dot(dx, dy)
    if metric.startswith("covariance_"):
        return _decimal(cross / (len(left) - int(metric == "covariance_sample")))
    norm_squared = _dot(dx, dx) * _dot(dy, dy)
    if not norm_squared:
        raise ValueError("Correlation requires nonconstant series")
    return _root(cross**2 / norm_squared, negative=cross < 0)


def _dispersion(metric: str, values: _Series) -> Decimal:
    centered = _center(values)
    variance = _dot(centered, centered) / (len(values) - int(metric.endswith("_sample")))
    if metric == "zscore":
        if not variance:
            raise ValueError("Z-score requires positive population variance")
        return _root(centered[-1] ** 2 / variance, negative=centered[-1] < 0)
    return _root(variance) if metric.startswith("std_") else _decimal(variance)


def calculate(
    metric: str,
    values: tuple[Decimal, ...],
    *,
    other: tuple[Decimal, ...] | None = None,
    percentile: Decimal | None = None,
) -> Decimal:
    """Evaluate the v1 method. Missing samples must be classified by the caller."""
    spec = get_metric(metric)
    if len(values) < spec.min_samples:
        raise ValueError(f"{metric} requires at least {spec.min_samples} observations")
    if spec.requires_other != (other is not None):
        raise ValueError("Unexpected or missing secondary series")
    if spec.requires_percentile != (percentile is not None):
        raise ValueError("Unexpected or missing percentile")
    series = tuple(map(_fraction, values))
    if other is not None:
        if len(other) != len(series):
            raise ValueError("Paired series must be aligned and of equal length")
        paired = tuple(map(_fraction, other))
        if metric == "weighted_mean":
            total = sum(paired, _ZERO)
            if min(paired) < 0 or not total:
                raise ValueError("Weights must be nonnegative with positive sum")
            return _decimal(_dot(series, paired) / total)
        return _association(metric, series, paired)
    if percentile is not None:
        p = _fraction(percentile)
        if not 0 <= p <= 100:
            raise ValueError("Percentile must be between 0 and 100")
        return _percentile(series, p)
    if spec.family == "returns":
        prices = series if metric == "cumulative_return" else series[-2:]
        if min(prices) <= 0:
            raise ValueError("Returns require positive prices")
        ratio = prices[-1] / prices[0]
        return _log(ratio) if metric == "log_return" else _decimal(ratio - 1)
    if spec.family == "dispersion":
        return _dispersion(metric, series)
    if metric == "median":
        return _percentile(series, Fraction(50))
    if metric == "min":
        return min(values)
    if metric == "max":
        return max(values)
    total = sum(series, _ZERO)
    return _decimal(total if metric == "sum" else total / len(series))
