"""Versioned normalization of the last value in an eligible trailing window.

The caller supplies complete observations ordered by interval end and known at
the decision cutoff. The window includes the observation being normalized.
"""

from collections.abc import Mapping
from decimal import Decimal
from fractions import Fraction
from types import MappingProxyType

from quantcore.quantitative.metrics import MetricSpec, _decimal, _fraction, _percentile, calculate

_FORMULAS = {
    "normalization_zscore": "(last - mean) / population_stddev",
    "normalization_percentile": "(average_tied_rank(last) - 1) / (n - 1)",
    "normalization_min_max": "(last - min) / (max - min)",
    "normalization_robust": "(last - R7_percentile(50)) / (R7_percentile(75) - R7_percentile(25))",
    "normalization_relative": "(last - first) / abs(first)",
}

NORMALIZATIONS: Mapping[str, MetricSpec] = MappingProxyType(
    {
        metric_id: MetricSpec(
            metric_id,
            "normalization",
            formula,
            unit_rule="dimensionless",
            min_samples=2,
            quality="Complete, ordered observations eligible at the cutoff and a nonzero scale.",
        )
        for metric_id, formula in _FORMULAS.items()
    }
)


def calculate_normalization(method: str, values: tuple[Decimal, ...]) -> Decimal:
    """Normalize the last observation, raising ValueError for undefined scales."""
    spec = NORMALIZATIONS[method]
    if len(values) < spec.min_samples:
        raise ValueError(f"{method} requires at least {spec.min_samples} observations")
    if method == "normalization_zscore":
        return calculate("zscore", values)

    window = tuple(map(_fraction, values))
    current = window[-1]
    if method == "normalization_percentile":
        below = sum(value < current for value in window)
        tied = sum(value == current for value in window)
        return _decimal(Fraction(2 * below + tied - 1, 2 * (len(window) - 1)))
    if method == "normalization_min_max":
        center = min(window)
        scale = max(window) - center
    elif method == "normalization_robust":
        center = Fraction(_percentile(window, Fraction(50)))
        scale = Fraction(_percentile(window, Fraction(75))) - Fraction(
            _percentile(window, Fraction(25))
        )
    else:
        center = window[0]
        scale = abs(center)

    if not scale:
        raise ValueError(f"{method} requires a nonzero scale")
    return _decimal((current - center) / scale)
