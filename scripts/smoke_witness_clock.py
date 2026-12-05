"""Observe frozen USD-M evidence with a freshly monitored public exchange clock."""

import json
import shutil
import sqlite3
import tempfile
from contextlib import closing
from datetime import UTC, datetime
from decimal import Decimal
from hashlib import sha256
from pathlib import Path
from time import monotonic

import httpx

from quantcore.domain.futures import FuturesObservation
from quantcore.market_data.clock import ClockMonitor, ClockOptions
from quantcore.market_data.futures_sqlite import SQLiteFuturesStore
from quantcore.market_data.futures_witness import observe_futures_series
from quantcore.market_data.futures_witness_store import SQLiteFuturesWitnessStore
from quantcore.market_data.witnessed_derivatives import WitnessedDerivative
from quantcore.quantitative.feature_bundle import FeatureBundle
from quantcore.quantitative.feature_bundle_store import SQLiteFeatureBundleStore


def main() -> None:
    source = Path(".artifacts/audit-2.4/usdm.sqlite")
    digest = sha256(source.read_bytes()).hexdigest()
    if digest != "f79cbcc296da6cd566811177bf953155e2b8e7f2c79ed323d37195a4a90658e7":
        raise ValueError("source hash mismatch")
    clock = ClockMonitor(ClockOptions(), lambda: datetime.now(UTC), monotonic)
    _, start = clock.read()
    response = httpx.get("https://fapi.binance.com/fapi/v1/time", timeout=10)
    response.raise_for_status()
    received, end = clock.read()
    value = response.json()["serverTime"]
    if type(value) is not int:
        raise ValueError("invalid exchange time")
    exchange = datetime.fromtimestamp(value / 1000, tz=UTC)
    clock.observe(exchange, received, (end - start) * 1000, end)
    with tempfile.TemporaryDirectory() as temp:
        path = Path(temp) / "snapshot.sqlite"
        shutil.copyfile(source, path)
        with closing(sqlite3.connect(path)) as db:
            raw = db.execute(
                "SELECT observation FROM futures_series_v1 WHERE symbol=? AND series=? LIMIT 1",
                ("BTCUSDT", "open_interest:5m"),
            ).fetchone()
        if raw is None:
            raise ValueError("no source observation")
        instrument = FuturesObservation.model_validate_json(raw[0]).instrument
        witness = observe_futures_series(
            SQLiteFuturesStore(path),
            instrument=instrument,
            series="open_interest:5m",
            clock=clock,
            capture_barrier=True,
        )
        receipt_store = SQLiteFuturesWitnessStore(Path(".artifacts/audit-2.5/witnesses.sqlite"))
        receipt_store.save(witness)
        stored = receipt_store.get(witness.sha256)
        if stored is None:
            raise ValueError("witness was not stored")
        result = WitnessedDerivative.calculate(stored, percentile=Decimal(50))
        bundle = FeatureBundle.build(as_of=witness.observed_at, entries=[result.bundle_entry()])
        bundles = SQLiteFeatureBundleStore(Path(".artifacts/audit-2.5/witness-bundles.sqlite"))
        bundles.save(bundle)
        loaded = bundles.get(bundle.identity)
        if (
            loaded is None
            or WitnessedDerivative.reproduce_entry(loaded.entries[0], receipt_store) != result
        ):
            raise ValueError("bundle replay failed")
        print(
            json.dumps(
                {
                    "source_sha256": digest,
                    "bundle_sha256": bundle.identity,
                    "series": witness.series,
                    "instrument": instrument.symbol,
                    "observed_at": witness.observed_at.isoformat(),
                    "clock_quality": witness.clock_quality,
                    "barrier": witness.barrier.model_dump(mode="json") if witness.barrier else None,
                    "clock_offset_ms": clock.sample.offset_ms if clock.sample else None,
                    "clock_uncertainty_ms": clock.sample.uncertainty_ms if clock.sample else None,
                    "observations": len(witness.variants),
                    "witness_sha256": witness.sha256,
                    "feature_observations": result.feature.result.observations,
                }
            )
        )


if __name__ == "__main__":
    main()
