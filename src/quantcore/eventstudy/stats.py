"""Statistics of the Event Study Engine: cluster means, bootstrap, p-values, multiplicity.

Events close in time or on the same calendar bucket are dependent, so abnormal outcomes
are first averaged within time clusters (one value per cluster, in time order) and the
dependence between consecutive clusters is handled by the stationary bootstrap. The
bootstrap p-value resamples the *centered* cluster values (the null of mean zero) with
the same seed and block length, so a seed reproduces every figure.
"""

import random
from collections import defaultdict
from collections.abc import Mapping, Sequence
from datetime import datetime, timedelta
from decimal import Decimal, localcontext

from quantcore.execution.model import CONTEXT
from quantcore.performance.bootstrap import bootstrap_interval, default_block_length
from quantcore.performance.contracts import Interval, PerformanceSpec


def cluster_values(
    observations: Sequence[tuple[datetime, Decimal]], span: timedelta
) -> tuple[Decimal, ...]:
    """Mean abnormal outcome of each ``span`` bucket (UTC epoch grid), in time order."""

    seconds = int(span.total_seconds())
    buckets: dict[int, list[Decimal]] = defaultdict(list)
    for at, value in observations:
        buckets[int(at.timestamp()) // seconds].append(value)
    with localcontext(CONTEXT):
        return tuple(sum(buckets[k], Decimal(0)) / len(buckets[k]) for k in sorted(buckets))


def mean_interval(
    name: str, values: Sequence[Decimal], spec: PerformanceSpec, minimum: int
) -> Interval:
    """Stationary-bootstrap percentile interval of the mean of cluster values."""

    def average(sample: Sequence[Decimal]) -> Decimal | None:
        return sum(sample, Decimal(0)) / len(sample) if sample else None

    return bootstrap_interval(name, values, average, spec, method="stationary", minimum=minimum)


def bootstrap_p_value(
    values: Sequence[Decimal],
    spec: PerformanceSpec,
    *,
    sign: int,
    two_sided: bool,
) -> Decimal | None:
    """Bootstrap p-value of mean = 0, from resamples of the centered cluster values."""

    n = len(values)
    if n < 2:
        return None
    with localcontext(CONTEXT):
        mean = sum(values, Decimal(0)) / n
        centered = [v - mean for v in values]
        block = spec.block_length or default_block_length(n)
        rng = random.Random(spec.seed + 1)
        restart = 1 / block
        hits = 0
        for _ in range(spec.resamples):
            index = int(rng.random() * n)
            total = centered[index]
            for _ in range(n - 1):
                index = int(rng.random() * n) if rng.random() < restart else (index + 1) % n
                total += centered[index]
            resampled = total / n
            if (abs(resampled) >= abs(mean)) if two_sided else (sign * resampled >= sign * mean):
                hits += 1
        return Decimal(1 + hits) / Decimal(1 + spec.resamples)


def permutation_p_value(observed: Decimal, nulls: Sequence[Decimal], *, two_sided: bool) -> Decimal:
    """Empirical p-value of ``observed`` among placebo effects (add-one, never zero)."""

    hits = sum(1 for v in nulls if (abs(v) >= abs(observed) if two_sided else v >= observed))
    return Decimal(1 + hits) / Decimal(1 + len(nulls))


def adjust(p_values: Mapping[str, Decimal], method: str) -> dict[str, Decimal]:
    """Holm (family-wise error) or Benjamini-Hochberg (false discovery) adjusted p-values."""

    m = len(p_values)
    order = sorted(p_values, key=lambda k: (p_values[k], k))
    adjusted: dict[str, Decimal] = {}
    if method == "holm":
        running = Decimal(0)
        for rank, key in enumerate(order):
            running = max(running, min(Decimal(1), p_values[key] * (m - rank)))
            adjusted[key] = running
    elif method == "benjamini_hochberg":
        running = Decimal(1)
        for rank in range(m - 1, -1, -1):
            key = order[rank]
            running = min(running, p_values[key] * m / (rank + 1))
            adjusted[key] = running
    else:
        raise ValueError(f"unknown correction {method}")
    return adjusted
