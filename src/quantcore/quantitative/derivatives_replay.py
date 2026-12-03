"""Deterministic batch and incremental replay of durable derivative observations."""

from collections.abc import Iterable, Iterator
from datetime import datetime
from decimal import Decimal
from typing import Literal

from pydantic import TypeAdapter

from quantcore.domain.futures import FuturesObservation
from quantcore.domain.ohlcv import UTCTimestamp
from quantcore.quantitative.derivatives_funding import FundingMetrics, funding_metrics
from quantcore.quantitative.derivatives_oi import OpenInterestMetrics, open_interest_metrics
from quantcore.quantitative.derivatives_ratios import RatioMetrics, ratio_metrics

_STAMP = TypeAdapter[datetime](UTCTimestamp)
type Family = Literal["funding", "open_interest", "long_short"]
type Result = FundingMetrics | OpenInterestMetrics | RatioMetrics


class DerivativesReplay:
    """Retain delivered observations and evaluate at monotonic decision cutoffs."""

    def __init__(
        self, family: Family, *, percentile: Decimal, max_observations: int = 4096
    ) -> None:
        if family not in ("funding", "open_interest", "long_short"):
            raise ValueError("unsupported derivatives family")
        if type(max_observations) is not int or max_observations < 1:
            raise ValueError("positive observation capacity required")
        self._family = family
        self._percentile = percentile
        self._limit = max_observations
        self._rows: list[FuturesObservation] = []
        self._cutoff: datetime | None = None

    def advance(self, observation: FuturesObservation, *, as_of: datetime) -> Result:
        cutoff = _STAMP.validate_python(as_of)
        if self._cutoff is not None and cutoff < self._cutoff:
            raise ValueError("replay cutoff cannot move backwards")
        if observation.committed_at is None or observation.committed_at > cutoff:
            raise ValueError("replay observation must be committed by the cutoff")
        if len(self._rows) >= self._limit:
            raise ValueError("replay capacity exceeded")
        candidate = (*self._rows, observation)
        if self._family == "funding":
            result: Result = funding_metrics(candidate, as_of=cutoff, percentile=self._percentile)
        elif self._family == "open_interest":
            result = open_interest_metrics(candidate, as_of=cutoff, percentile=self._percentile)
        else:
            result = ratio_metrics(candidate, as_of=cutoff, percentile=self._percentile)
        # State mutates only after successful evaluation; retries are safe.
        self._rows.append(observation)
        self._cutoff = cutoff
        return result


def replay_batch(
    family: Family,
    updates: Iterable[tuple[FuturesObservation, datetime]],
    *,
    percentile: Decimal,
    max_observations: int = 4096,
) -> Iterator[Result]:
    engine = DerivativesReplay(family, percentile=percentile, max_observations=max_observations)
    for observation, cutoff in updates:
        yield engine.advance(observation, as_of=cutoff)
