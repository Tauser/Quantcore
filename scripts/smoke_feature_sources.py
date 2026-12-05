"""Check USD-M audited feature input against a frozen real SQLite snapshot."""

import json
import shutil
import sqlite3
import tempfile
from contextlib import closing
from datetime import datetime, timedelta
from hashlib import sha256
from pathlib import Path

from quantcore.domain.futures import FuturesObservation
from quantcore.market_data.feature_futures import read_futures_close_series
from quantcore.market_data.futures_sqlite import SQLiteFuturesStore


def main() -> None:
    source = Path(".artifacts/audit-2.4/basis-futures.sqlite")
    source_hash = sha256(source.read_bytes()).hexdigest()
    expected = "22a5afbfae765399d40504265548eb045acbf63d08610e844de7f79947504c1c"
    if source_hash != expected:
        raise ValueError("snapshot hash mismatch")
    cutoff = datetime.fromisoformat("2026-12-03T06:43:00.263319Z")
    with tempfile.TemporaryDirectory() as temp:
        copy = Path(temp) / "source.sqlite"
        shutil.copyfile(source, copy)
        with closing(sqlite3.connect(copy)) as db:
            raw = db.execute(
                "SELECT observation FROM futures_series_v1 WHERE symbol = ? AND series = ? LIMIT 1",
                ("BTCUSDT", "ohlcv:1m:final"),
            ).fetchone()
        if raw is None:
            raise ValueError("missing source observations")
        instrument = FuturesObservation.model_validate_json(raw[0]).instrument
        store = SQLiteFuturesStore(copy)
        before = read_futures_close_series(
            store,
            instrument=instrument,
            interval="1m",
            purpose="research",
            as_of=cutoff - timedelta(microseconds=1),
        )
        after = read_futures_close_series(
            store, instrument=instrument, interval="1m", purpose="research", as_of=cutoff
        )
        if (
            before.samples
            or len(after.samples) != 40
            or len(after.variants) != 40
            or any(s.quality != "valid" for s in after.samples)
        ):
            raise ValueError("unexpected feature source coverage or qualification")
    print(
        json.dumps(
            {
                "source_sha256": source_hash,
                "symbol": instrument.symbol,
                "as_of": cutoff.isoformat(),
                "samples_before_commit": len(before.samples),
                "qualified_samples": len(after.samples),
                "durable_variants": len(after.variants),
            }
        )
    )


if __name__ == "__main__":
    main()
