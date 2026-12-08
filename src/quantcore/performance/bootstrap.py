"""Seeded bootstrap intervals (F5.3) for dependent returns and for trades.

Returns of consecutive periods are serially dependent, so they are resampled in blocks:
the stationary bootstrap of Politis and Romano draws blocks of geometric length (mean
``block_length``) with wraparound. Trades are resampled i.i.d., which ignores the overlap
of trades that coexist in time and is declared as such. The generator is
``random.Random(seed)`` consumed only through ``random()``, so a seed reproduces the
interval; the interval is the plain percentile one (no bias correction).
"""

import random
from collections.abc import Callable, Sequence
from decimal import Decimal, localcontext
from typing import Literal

from quantcore.execution.model import CONTEXT
from quantcore.performance.contracts import Interval, PerformanceSpec

MAX_DISCARDED_SHARE = Decimal("0.1")

type Statistic = Callable[[Sequence[Decimal]], Decimal | None]


def default_block_length(n: int) -> int:
    """``round(n ** (1/3))``, at least 1: the usual rule of thumb, declared, not tuned."""

    return max(1, int(round(n ** (1 / 3))))


def _stationary_indices(n: int, block: int, rng: random.Random) -> list[int]:
    restart = 1 / block
    indices = [int(rng.random() * n)]
    for _ in range(n - 1):
        if rng.random() < restart:
            indices.append(int(rng.random() * n))
        else:
            indices.append((indices[-1] + 1) % n)
    return indices


def _iid_indices(n: int, rng: random.Random) -> list[int]:
    return [int(rng.random() * n) for _ in range(n)]


def bootstrap_interval(
    name: str,
    values: Sequence[Decimal],
    statistic: Statistic,
    spec: PerformanceSpec,
    *,
    method: Literal["stationary", "iid"],
    minimum: int,
) -> Interval:
    """Percentile interval of ``statistic`` over resamples of ``values``."""

    n = len(values)
    block = (spec.block_length or default_block_length(n)) if method == "stationary" else None
    label = (
        f"stationary-bootstrap(mean block {block})" if method == "stationary" else "iid-bootstrap"
    )

    def empty(reason: str, point: Decimal | None = None, discarded: int = 0) -> Interval:
        return Interval(
            statistic=name,
            method=label,
            confidence=spec.confidence,
            resamples=spec.resamples,
            low=None,
            high=None,
            point=point,
            block_length=block,
            seed=spec.seed,
            discarded=discarded,
            undefined_reason=reason,
        )

    if n < minimum:
        return empty(f"insufficient_sample: {n} < {minimum}")
    point = statistic(values)
    if point is None:
        return empty("statistic_undefined_on_the_sample")
    rng = random.Random(spec.seed)
    draws: list[Decimal] = []
    discarded = 0
    with localcontext(CONTEXT):
        for _ in range(spec.resamples):
            picks = _iid_indices(n, rng) if block is None else _stationary_indices(n, block, rng)
            value = statistic([values[i] for i in picks])
            if value is None:
                discarded += 1
            else:
                draws.append(value)
        if Decimal(discarded) > MAX_DISCARDED_SHARE * Decimal(spec.resamples):
            return empty("too_many_undefined_resamples", point, discarded)
        draws.sort()
        tail = (1 - spec.confidence) / 2
        last = len(draws) - 1
        low = draws[min(last, int(tail * len(draws)))]
        high = draws[max(0, last - int(tail * len(draws)))]
    return Interval(
        statistic=name,
        method=label,
        confidence=spec.confidence,
        resamples=spec.resamples,
        low=low,
        high=high,
        point=point,
        block_length=block,
        seed=spec.seed,
        discarded=discarded,
    )
