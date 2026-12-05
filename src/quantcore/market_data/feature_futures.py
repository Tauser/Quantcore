"""Research feature inputs from persisted Binance USD-M candle evidence."""

from dataclasses import dataclass, field
from datetime import datetime
from hashlib import sha256
from typing import Literal, get_args

from pydantic import TypeAdapter

from quantcore.domain.futures import (
    CandleInterval,
    FuturesCandle,
    FuturesObservation,
    PerpetualInstrument,
)
from quantcore.domain.ohlcv import UTCTimestamp
from quantcore.market_data.futures_recovery import candle_floor
from quantcore.market_data.futures_sqlite import (
    FuturesReadPurpose,
    SQLiteFuturesStore,
    _identity,
    _require_research,
)
from quantcore.quantitative.contracts import Sample, SeriesId

_STAMP = TypeAdapter[datetime](UTCTimestamp)
_INTERVALS = get_args(CandleInterval)


@dataclass(frozen=True, slots=True)
class FuturesCandleEvidence:
    observation: FuturesObservation
    reference: str


@dataclass(frozen=True, slots=True)
class FuturesFeatureInput:
    """A research replay at a declared cutoff, with all matching stored variants."""

    series: SeriesId
    as_of: datetime
    samples: tuple[Sample, ...]
    variants: tuple[FuturesCandleEvidence, ...]
    eligibility: Literal["research_only"] = field(init=False, default="research_only")


def read_futures_close_series(
    store: SQLiteFuturesStore,
    *,
    instrument: PerpetualInstrument,
    interval: CandleInterval,
    as_of: datetime,
    purpose: FuturesReadPurpose = "confirmatory",
) -> FuturesFeatureInput:
    """Read native final candles for research using the unpaged audit query.

    The returned samples use stored certificate timestamps for the requested
    replay. Concurrent publication can change the replay at the same cutoff.
    The source retains REST and WebSocket variants as separate evidence.
    """
    _require_research(purpose)
    cutoff = _STAMP.validate_python(as_of)
    if interval not in _INTERVALS:
        raise ValueError("unsupported USD-M candle interval")
    series_key = f"ohlcv:{interval}:final"
    rows = store.audit_series_as_of(instrument.symbol, series_key, cutoff)
    variants = []
    slots: dict[datetime, list[tuple[FuturesCandleEvidence, str, datetime]]] = {}
    for row in rows:
        data = row.data
        commit = row.committed_at
        if row.instrument != instrument:
            raise ValueError("USD-M candle audit returned mismatched instrument metadata")
        if (
            not isinstance(data, FuturesCandle)
            or data.interval != interval
            or not data.final
            or row.event_at != data.end_at
            or row.temporal_status != "qualified"
            or not row.chronological
            or row.available_at is None
            or commit is None
            or not row.processed_at <= row.available_at <= commit <= cutoff
        ):
            raise ValueError("USD-M candle audit returned ineligible evidence")
        if data.open_at != candle_floor(data.open_at, interval):
            raise ValueError("USD-M candle audit returned a candle outside its UTC cadence")
        _, _, fingerprint = _identity(row)
        reference = "usd-m:sha256:" + sha256(row.model_dump_json().encode()).hexdigest()
        evidence = FuturesCandleEvidence(observation=row, reference=reference)
        variants.append(evidence)
        slots.setdefault(data.end_at, []).append((evidence, fingerprint, commit))

    samples = []
    for end_at, slot in sorted(slots.items()):
        # A schema enrichment may add statistics without changing the native candle.
        fingerprints = [fingerprint.partition(".") for _, fingerprint, _ in slot]
        base_variants = {base for base, _, _ in fingerprints}
        statistics_variants = {stats for _, _, stats in fingerprints if stats}
        if len(base_variants) > 1 or len(statistics_variants) > 1:
            references = sorted({evidence.reference for evidence, _, _ in slot})
            samples.append(
                Sample(
                    end_at=end_at,
                    available_at=max(commit for _, _, commit in slot),
                    value=None,
                    quality="conflict",
                    reference="usd-m:conflict:sha256:"
                    + sha256("\n".join(references).encode()).hexdigest(),
                )
            )
            continue
        evidence, _, commit = min(slot, key=lambda item: (item[2], item[0].reference))
        candle = evidence.observation.data
        assert isinstance(candle, FuturesCandle)
        samples.append(
            Sample(
                end_at=end_at, available_at=commit, value=candle.close, reference=evidence.reference
            )
        )

    return FuturesFeatureInput(
        series=SeriesId(
            venue=instrument.venue,
            market=instrument.market,
            instrument=instrument.symbol,
            source="futures_series_v1",
            dataset=f"{series_key}:close",
            version="1",
            unit=instrument.quote_asset,
        ),
        as_of=cutoff,
        samples=tuple(samples),
        variants=tuple(variants),
    )
