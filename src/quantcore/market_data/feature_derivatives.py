"""Load open interest and funding populations for research calculations."""

from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import datetime
from typing import Literal, get_args

from pydantic import TypeAdapter

from quantcore.domain.futures import (
    FundingRate,
    FuturesObservation,
    MetricPeriod,
    OpenInterest,
    PerpetualInstrument,
)
from quantcore.domain.ohlcv import UTCTimestamp
from quantcore.market_data.binance_futures import FUNDING, OPEN_INTEREST, OPEN_INTEREST_HISTORY
from quantcore.market_data.futures_sqlite import (
    FuturesReadPurpose,
    SQLiteFuturesStore,
    _require_research,
)

_TIMESTAMP = TypeAdapter[datetime](UTCTimestamp)
_PERIODS = get_args(MetricPeriod)
type FundingState = Literal["applied", "announced"]
type FundingRateType = Literal["Regular", "Special"]


@dataclass(frozen=True, slots=True)
class DerivativesFeatureInput:
    """The stored variants matching the requested research replay cutoff.

    Missing observations remain absent. A successful read establishes neither
    historical source coverage nor that any particular event was observed.
    The stored certificate timestamp is distinct from the time a concurrent
    reader first verified that the certificate was visible.
    """

    instrument: PerpetualInstrument
    series: str
    as_of: datetime
    variants: tuple[FuturesObservation, ...]
    conflict_events: tuple[datetime, ...]
    storage_version: Literal[1] = 1
    eligibility: Literal["research_only"] = field(init=False, default="research_only")

    @property
    def observations(self) -> tuple[FuturesObservation, ...]:
        """Expose observations to F2.4 only when the population has no conflict."""
        if self.conflict_events:
            raise ValueError("conflicting derivatives values at the cutoff")
        return self.variants


def _read(
    store: SQLiteFuturesStore,
    instrument: PerpetualInstrument,
    series: str,
    as_of: datetime,
    *,
    resource: str,
    matches_population: Callable[[FuturesObservation, datetime], bool],
) -> DerivativesFeatureInput:
    cutoff = _TIMESTAMP.validate_python(as_of)
    if instrument.schema_version != 1:
        raise ValueError("unsupported instrument schema version")
    variants = store.audit_series_as_of(instrument.symbol, series, cutoff)
    first: dict[datetime, FuturesObservation] = {}
    conflicts: set[datetime] = set()
    for row in variants:
        if row.instrument != instrument:
            raise ValueError("derivatives audit returned mismatched instrument metadata")
        if row.resource != resource:
            raise ValueError("derivatives audit returned a mismatched source resource")
        event, available, commit = row.event_at, row.available_at, row.committed_at
        if (
            row.schema_version != 1
            or row.temporal_status != "qualified"
            or not row.chronological
            or event is None
            or available is None
            or commit is None
            or not event <= row.processed_at <= available <= commit <= cutoff
            or not matches_population(row, event)
        ):
            raise ValueError("derivatives audit returned ineligible or mismatched evidence")

        prior = first.setdefault(event, row)
        if prior.data != row.data:
            conflicts.add(event)

    return DerivativesFeatureInput(instrument, series, cutoff, variants, tuple(sorted(conflicts)))


def read_open_interest_series(
    store: SQLiteFuturesStore,
    *,
    instrument: PerpetualInstrument,
    as_of: datetime,
    period: MetricPeriod | None = None,
    purpose: FuturesReadPurpose = "confirmatory",
) -> DerivativesFeatureInput:
    """Replay snapshot OI or one historical OI period for research."""
    _require_research(purpose)
    if period is not None and period not in _PERIODS:
        raise ValueError("unsupported open interest period")

    def matches(row: FuturesObservation, _event: datetime) -> bool:
        return (
            isinstance(row.data, OpenInterest)
            and row.data.period == period
            and row.transport == "rest"
        )

    return _read(
        store,
        instrument,
        f"open_interest:{period or 'snapshot'}",
        as_of,
        resource=OPEN_INTEREST if period is None else OPEN_INTEREST_HISTORY,
        matches_population=matches,
    )


def read_funding_series(
    store: SQLiteFuturesStore,
    *,
    instrument: PerpetualInstrument,
    as_of: datetime,
    state: FundingState,
    rate_type: FundingRateType | None = None,
    purpose: FuturesReadPurpose = "confirmatory",
) -> DerivativesFeatureInput:
    """Replay one funding population for research using stored certificates.

    The announced effective time can follow the decision cutoff. The reader
    preserves each announcement without promoting it to a settlement.
    """
    _require_research(purpose)
    if state not in ("applied", "announced") or rate_type not in ("Regular", "Special", None):
        raise ValueError("unsupported funding population")
    if state == "announced" and rate_type is not None:
        raise ValueError("announced funding does not have a settlement rate type")

    def matches(row: FuturesObservation, event: datetime) -> bool:
        data = row.data
        if not isinstance(data, FundingRate) or (data.state, data.rate_type) != (state, rate_type):
            return False
        if state == "applied":
            return row.transport == "rest" and event == data.effective_at
        return (
            row.transport == "websocket" and row.published_at == event and event < data.effective_at
        )

    return _read(
        store,
        instrument,
        f"funding:{state}:{rate_type or 'unspecified'}",
        as_of,
        resource=FUNDING if state == "applied" else f"{instrument.symbol.lower()}@markPrice@1s",
        matches_population=matches,
    )
