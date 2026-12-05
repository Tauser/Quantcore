"""Catalog of versioned F2.4 computations and their coverage assumptions."""

from dataclasses import dataclass
from types import MappingProxyType


@dataclass(frozen=True, slots=True)
class DerivativesMetricSpec:
    version: str
    formula: str
    units: str
    coverage: str
    implementation: str


REGISTRY = MappingProxyType(
    {
        "open_interest": DerivativesMetricSpec(
            "1",
            "level, change, mean, zscore and R7 percentile",
            "base and published quote",
            "qualified single instrument and period",
            "derivatives_oi.open_interest_metrics",
        ),
        "open_interest_notional": DerivativesMetricSpec(
            "1",
            "base open interest times prior mark/index price",
            "quote",
            "causally aligned observed inputs",
            "derivatives_market.open_interest_notional",
        ),
        "funding": DerivativesMetricSpec(
            "1",
            "rate, change, mean, dispersion and R7 percentile",
            "dimensionless rate",
            "applied and announced populations remain separate",
            "derivatives_funding.funding_metrics",
        ),
        "funding_match": DerivativesMetricSpec(
            "1",
            "applied rate minus latest qualified pre-settlement announcement",
            "rate",
            "matching effective time and instrument",
            "derivatives_alignment.match_funding",
        ),
        "funding_annualized": DerivativesMetricSpec(
            "1",
            "rate times calendar year divided by supplied settlement interval",
            "annualized rate",
            "indicative simple annualization",
            "derivatives_alignment.annualize_funding_observations",
        ),
        "price_basis": DerivativesMetricSpec(
            "1",
            "numerator minus denominator, divided by denominator for relative basis",
            "quote/base, percent and bps",
            "aligned observed prices",
            "derivatives_basis.price_basis",
        ),
        "long_short": DerivativesMetricSpec(
            "1",
            "published ratio, fractions, change, mean, zscore and R7 percentile",
            "ratio and fractions",
            "one instrument, period and population",
            "derivatives_ratios.ratio_metrics",
        ),
        "liquidations": DerivativesMetricSpec(
            "1",
            "observed snapshots, fill quantities, price concentrations and notional",
            "base, quote and records/second",
            "sampled source snapshots",
            "derivatives_liquidations.observed_liquidations",
        ),
        "correlation": DerivativesMetricSpec(
            "1",
            "population covariance and Pearson correlation",
            "input unit product and ratio",
            "explicit causal pairs",
            "derivatives_relations.correlate_aligned",
        ),
        "relative_series": DerivativesMetricSpec(
            "1",
            "returns, return difference, ratio, covariance and Pearson correlation",
            "ratio and input unit product",
            "explicit causal pairs with matching units",
            "derivatives_relations.relative_series_metrics",
        ),
    }
)
