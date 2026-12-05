"""Verify derivative feature reads against two frozen real USD-M databases."""

import json
import shutil
import sqlite3
import tempfile
from contextlib import closing
from dataclasses import dataclass
from datetime import datetime, timedelta
from decimal import Decimal
from hashlib import sha256
from pathlib import Path

from quantcore.domain.futures import FuturesObservation, MetricPeriod, PerpetualInstrument
from quantcore.market_data.feature_derivatives import (
    DerivativesFeatureInput,
    FundingRateType,
    FundingState,
    read_funding_series,
    read_open_interest_series,
)
from quantcore.market_data.futures_sqlite import SQLiteFuturesStore
from quantcore.quantitative.derivatives_funding import funding_metrics
from quantcore.quantitative.derivatives_oi import open_interest_metrics


@dataclass(frozen=True, slots=True)
class Population:
    key: str
    count: int
    period: MetricPeriod | None = None
    state: FundingState | None = None
    rate_type: FundingRateType | None = None

    def read(
        self, store: SQLiteFuturesStore, instrument: PerpetualInstrument, cutoff: datetime
    ) -> DerivativesFeatureInput:
        if self.state is None:
            return read_open_interest_series(
                store, instrument=instrument, period=self.period, purpose="research", as_of=cutoff
            )
        return read_funding_series(
            store,
            instrument=instrument,
            state=self.state,
            rate_type=self.rate_type,
            purpose="research",
            as_of=cutoff,
        )


_ARTIFACTS = (
    (
        Path(".artifacts/audit-2.4/stream.sqlite"),
        "34a7eab3573b1d46417575a1dd81728f4b14895231f91c4d999a4fb52577228b",
        (
            Population("open_interest:5m", 3, period="5m"),
            Population("funding:applied:Regular", 3, state="applied", rate_type="Regular"),
            Population("funding:announced:unspecified", 59, state="announced"),
        ),
    ),
    (
        Path(".artifacts/audit-2.4/usdm.sqlite"),
        "f79cbcc296da6cd566811177bf953155e2b8e7f2c79ed323d37195a4a90658e7",
        (Population("open_interest:5m", 288, period="5m"), Population("open_interest:snapshot", 1)),
    ),
)


def _verify(
    copy: Path, store: SQLiteFuturesStore, symbol: str, population: Population
) -> dict[str, object]:
    with closing(sqlite3.connect(copy)) as db:
        count, first_commit, last_commit, first_event, last_event = db.execute(
            """
            SELECT count(*), min(committed_at), max(committed_at), min(event_key), max(event_key)
            FROM futures_series_v1 WHERE symbol = ? AND series = ? AND committed_at IS NOT NULL
            """,
            (symbol, population.key),
        ).fetchone()
        raw = db.execute(
            "SELECT observation FROM futures_series_v1 "
            "WHERE symbol = ? AND series = ? AND committed_at IS NOT NULL LIMIT 1",
            (symbol, population.key),
        ).fetchone()
    if count != population.count or raw is None:
        raise ValueError("unexpected durable row count in frozen dataset")
    instrument = FuturesObservation.model_validate_json(raw[0]).instrument
    earliest, cutoff = datetime.fromisoformat(first_commit), datetime.fromisoformat(last_commit)
    before = population.read(store, instrument, earliest - timedelta(microseconds=1))
    after = population.read(store, instrument, cutoff)
    actual_events = tuple(row.event_at for row in after.observations)
    if (
        before.variants
        or len(after.variants) != count
        or actual_events[0] != datetime.fromisoformat(first_event)
        or actual_events[-1] != datetime.fromisoformat(last_event)
    ):
        raise ValueError("unexpected PIT count or event window")

    summary: dict[str, object] = {
        "symbol": symbol,
        "series": population.key,
        "event_start": first_event,
        "event_end": last_event,
        "first_commit": first_commit,
        "as_of": last_commit,
        "variants_before_first_commit": len(before.variants),
        "variants_at_cutoff": len(after.variants),
    }
    if population.state is None:
        result = open_interest_metrics(after.observations, as_of=cutoff, percentile=Decimal(50))
        if result.observations != count or result.available_at != cutoff:
            raise ValueError("unexpected open interest calculation coverage")
    else:
        funding = funding_metrics(after.observations, as_of=cutoff, percentile=Decimal(50))
        if funding.count != count or funding.available_at != cutoff:
            raise ValueError("unexpected funding calculation coverage")
        if population.state == "announced" and funding.effective_at <= cutoff:
            raise ValueError("frozen announcement should identify a future settlement")
        summary["effective_at"] = funding.effective_at.isoformat()
    return summary


def main() -> None:
    summaries = []
    with tempfile.TemporaryDirectory() as temp:
        for source, expected_hash, populations in _ARTIFACTS:
            source_hash = sha256(source.read_bytes()).hexdigest()
            if source_hash != expected_hash:
                raise ValueError("frozen source hash mismatch")
            copy = Path(temp) / source.name
            shutil.copyfile(source, copy)
            store = SQLiteFuturesStore(copy)
            summaries.append(
                {
                    "source": source.as_posix(),
                    "sha256": source_hash,
                    "populations": [
                        _verify(copy, store, symbol, population)
                        for symbol in ("BTCUSDT", "ETHUSDT")
                        for population in populations
                    ],
                }
            )
    print(json.dumps(summaries, indent=2))


if __name__ == "__main__":
    main()
