"""Measure serial cache isolation across two assets and two recorded revision cutoffs."""

import argparse
import json
import platform
import sqlite3
from contextlib import closing
from datetime import datetime, timedelta
from decimal import Decimal
from hashlib import sha256
from math import ceil
from pathlib import Path
from tempfile import TemporaryDirectory
from time import perf_counter_ns, process_time_ns

from benchmark_feature_engine_real import _cpu_name, _peak_rss_bytes

from quantcore.domain.futures import FuturesObservation
from quantcore.market_data.feature_futures import FuturesFeatureInput, read_futures_close_series
from quantcore.market_data.futures_sqlite import SQLiteFuturesStore
from quantcore.quantitative.contracts import MetricParameters
from quantcore.quantitative.feature_engine import FeatureEngine, FeatureSnapshot

_DIGEST = "34a7eab3573b1d46417575a1dd81728f4b14895231f91c4d999a4fb52577228b"
_CUTOFFS = (
    datetime.fromisoformat("2026-12-03T06:39:00.374761Z"),
    datetime.fromisoformat("2026-12-03T06:39:06.232207Z"),
)
_WINDOW = MetricParameters(window_size=2, min_samples=2, step=timedelta(minutes=1))


def _requests(path: Path) -> list[FuturesFeatureInput]:
    payload = path.read_bytes()
    if sha256(payload).hexdigest() != _DIGEST:
        raise ValueError("unexpected multi-asset benchmark source")
    with TemporaryDirectory() as directory:
        copy = Path(directory) / "stream.sqlite"
        copy.write_bytes(payload)
        store = SQLiteFuturesStore(copy)
        with closing(sqlite3.connect(copy)) as db:
            instruments = []
            for symbol in ("BTCUSDT", "ETHUSDT"):
                (raw,) = db.execute(
                    "SELECT observation FROM futures_series_v1 WHERE symbol=? AND series=? LIMIT 1",
                    (symbol, "ohlcv:1m:final"),
                ).fetchone()
                instruments.append(FuturesObservation.model_validate_json(raw).instrument)
        return [
            read_futures_close_series(
                store, instrument=instrument, interval="1m", purpose="research", as_of=cutoff
            )
            for cutoff in _CUTOFFS
            for instrument in instruments
        ]


def _snapshot(engine: FeatureEngine, request: FuturesFeatureInput) -> FeatureSnapshot:
    return engine.snapshot(
        series=request.series,
        samples=request.samples,
        as_of=request.as_of,
        window_end=request.samples[-1].end_at,
        parameters=_WINDOW,
        metrics=("mean", "sum"),
        complete_revision_set=True,
    )


def run(path: Path, repeats: int) -> dict[str, object]:
    if repeats < 1:
        raise ValueError("positive repeat count required")
    requests = _requests(path)
    reference = [_snapshot(FeatureEngine(cache_capacity=0), request) for request in requests]
    if len({snapshot.identity for snapshot in reference}) != len(requests):
        raise ValueError("distinct instrument/cutoff requests share a snapshot identity")
    for request, snapshot in zip(requests, reference, strict=True):
        btc_revision = request.series.instrument == "BTCUSDT" and request.as_of == _CUTOFFS[1]
        quality = "conflict" if btc_revision else "valid"
        if len(request.samples) != 2 or any(
            result.quality != quality for result in snapshot.features
        ):
            raise ValueError("unexpected revision or coverage in frozen benchmark")
        values = [s.value for s in request.samples if s.value is not None]
        total = sum(values, Decimal(0))
        expected = (None, None) if quality == "conflict" else (total / 2, total)
        if tuple(result.value for result in snapshot.features) != expected:
            raise ValueError("snapshot differs from the two-candle reference")
    reports = []
    for capacity in (0, 2, 4):
        engine = FeatureEngine(cache_capacity=capacity)
        primed = [_snapshot(engine, request) for request in requests]
        hits = 0
        timings = []
        cpu = process_time_ns()
        wall = perf_counter_ns()
        for _ in range(repeats):
            for i, request in enumerate(requests):
                before = perf_counter_ns()
                result = _snapshot(engine, request)
                timings.append(perf_counter_ns() - before)
                hits += result is primed[i]
                if result != reference[i]:
                    raise ValueError("cross-instrument or cross-revision cache contamination")
        elapsed = perf_counter_ns() - wall
        cpu = process_time_ns() - cpu
        if hits != (len(timings) if capacity == 4 else 0):
            raise ValueError("unexpected repeated-request cache behavior")
        timings.sort()
        reports.append(
            dict(
                cache_capacity=capacity,
                hits=hits,
                calls=len(timings),
                wall_s=elapsed / 1e9,
                cpu_s=cpu / 1e9,
                verified_snapshots_per_second=len(timings) * 1e9 / elapsed,
                latency_ms={
                    f"p{p}": timings[ceil(len(timings) * p / 100) - 1] / 1e6 for p in (50, 95, 99)
                },
            )
        )
    system = platform.system()
    return dict(
        source_sha256=_DIGEST,
        cpu=_cpu_name(system),
        platform=platform.platform(),
        python=platform.python_version(),
        process_peak_rss_bytes=_peak_rss_bytes(system),
        requests=[
            dict(
                symbol=r.series.instrument,
                as_of=r.as_of.isoformat(),
                variants=len(r.variants),
                quality=s.features[0].quality,
                identity=s.identity,
            )
            for r, s in zip(requests, reference, strict=True)
        ],
        reports=reports,
    )


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--snapshot", type=Path, default=Path(".artifacts/audit-2.4/stream.sqlite"))
    parser.add_argument("--repeats", type=int, default=500)
    args = parser.parse_args()
    print(json.dumps(run(args.snapshot, args.repeats), indent=2))
