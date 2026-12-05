"""Verify the feature engine and UTC aggregation on frozen, audited USD-M candles."""

import argparse
import json
import sqlite3
from contextlib import closing
from datetime import datetime, timedelta
from decimal import Decimal, localcontext
from hashlib import sha256
from itertools import batched
from pathlib import Path

from quantcore.domain.futures import FuturesCandle, FuturesObservation
from quantcore.quantitative.contracts import MetricParameters, Sample, SeriesId
from quantcore.quantitative.feature_engine import FeatureEngine, IncrementalFeatureEngine
from quantcore.quantitative.feature_timeframes import Timeframe, aggregate_candles
from quantcore.quantitative.indicator_types import IndicatorBar

_SNAPSHOT = Path(".artifacts/audit-2.4/basis-futures.sqlite")
_SOURCE_HASH = "22a5afbfae765399d40504265548eb045acbf63d08610e844de7f79947504c1c"
_CUTOFF = datetime.fromisoformat("2026-12-03T06:43:00.263319Z")
_BEFORE_COMMIT = _CUTOFF - timedelta(microseconds=1)
_START = datetime.fromisoformat("2026-12-03T04:00:00Z")
_SOURCE_STEP = timedelta(minutes=1)
_WINDOW = 5
_METRICS = ("sum", "mean", "normalization_percentile")


def _read_snapshot(path: Path) -> tuple[tuple[IndicatorBar, ...], SeriesId, int]:
    if sha256(path.read_bytes()).hexdigest() != _SOURCE_HASH:
        raise ValueError("database differs from the frozen audit snapshot")
    with closing(sqlite3.connect(path.resolve().as_uri() + "?mode=ro&immutable=1", uri=True)) as db:
        if db.execute("PRAGMA integrity_check").fetchone() != ("ok",):
            raise ValueError("SQLite integrity failure")
        # Preserve all durable variants and their commit times. Duplicate slots below fail closed.
        query = """
            SELECT event_key, fingerprint, observation, committed_at FROM futures_series_v1
            WHERE symbol = 'BTCUSDT' AND series = 'ohlcv:1m:final' AND committed_at <= ?
            ORDER BY event_key, committed_at, fingerprint, source
        """
        rows = db.execute(query, (_CUTOFF.isoformat(),)).fetchall()
        before_commit = len(db.execute(query, (_BEFORE_COMMIT.isoformat(),)).fetchall())
    if len(rows) != 40 or before_commit:
        raise ValueError("audited minute coverage or pre-commit visibility changed")

    bars = []
    series = None
    for index, (event_key, fingerprint, raw, stamp) in enumerate(rows):
        commit = datetime.fromisoformat(stamp)
        row = FuturesObservation.model_validate_json(raw).model_copy(
            update={"committed_at": commit}
        )
        candle = row.data
        opened = _START + index * _SOURCE_STEP
        if (
            not isinstance(candle, FuturesCandle)
            or not candle.final
            or candle.interval != "1m"
            or candle.open_at != opened
            or opened != datetime.fromisoformat(event_key)
            or candle.end_at != opened + _SOURCE_STEP
            or row.temporal_status != "qualified"
            or row.available_at is None
            or not candle.end_at <= row.available_at <= commit <= _CUTOFF
            or row.instrument.symbol != "BTCUSDT"
            or row.transport != "rest"
        ):
            raise ValueError("unexpected candle, gap, conflict or unqualified commit")
        identity = SeriesId(
            venue=row.instrument.venue,
            market=row.instrument.market,
            instrument=row.instrument.symbol,
            source=row.resource,
            dataset="ohlcv:1m:final:close",
            version=str(candle.schema_version),
            unit=row.instrument.quote_asset,
        )
        if series is not None and identity != series:
            raise ValueError("database contains mixed candle series")
        series = identity
        bars.append(
            IndicatorBar(
                open_at=opened,
                end_at=candle.end_at,
                available_at=commit,
                open=candle.open,
                high=candle.high,
                low=candle.low,
                close=candle.close,
                base_volume=candle.base_volume,
                quote_volume=candle.quote_volume,
                reference=f"sha256:{_SOURCE_HASH}:{event_key}:{fingerprint}",
            )
        )
    if series is None:
        raise ValueError("no qualifying candle series")
    return tuple(bars), series, before_commit


def _aggregate(
    bars: tuple[IndicatorBar, ...], frame: Timeframe, minutes: int
) -> tuple[Sample, ...]:
    samples = []
    for chunk in batched(bars, minutes, strict=True):
        hit = aggregate_candles(
            bars, source_timeframe="1m", timeframe=frame, open_at=chunk[0].open_at, as_of=_CUTOFF
        )
        references = tuple(bar.reference for bar in chunk)
        release = max(bar.available_at for bar in chunk)
        expected = {
            "open": chunk[0].open,
            "high": max(bar.high for bar in chunk),
            "low": min(bar.low for bar in chunk),
            "close": chunk[-1].close,
            "base_volume": sum((bar.base_volume for bar in chunk), Decimal(0)),
            "quote_volume": sum(
                (bar.quote_volume for bar in chunk if bar.quote_volume is not None), Decimal(0)
            ),
        }
        if (
            hit.quality != "valid"
            or hit.kind != ("native" if minutes == 1 else "derived")
            or hit.expected_count != minutes
            or hit.valid_count != minutes
            or hit.available_at != release
            or hit.window.end_at != chunk[-1].end_at
            or hit.references != references
            or hit.bar is None
            or hit.bar.model_dump() != expected
        ):
            raise ValueError(f"{frame} result differs from manual OHLCV and coverage")
        reference = sha256(json.dumps(references, separators=(",", ":")).encode()).hexdigest()
        samples.append(
            Sample(
                end_at=hit.window.end_at,
                available_at=hit.available_at,
                value=hit.bar.close,
                reference=f"{frame}:sha256:{reference}",
            )
        )
    return tuple(samples)


def _verify_features(
    samples: tuple[Sample, ...], series: SeriesId, step: timedelta
) -> dict[str, object]:
    parameters = MetricParameters(window_size=_WINDOW, min_samples=_WINDOW, step=step)
    incremental = IncrementalFeatureEngine(series=series, parameters=parameters, metrics=_METRICS)
    batch = FeatureEngine()
    digest = sha256()
    verified = 0
    for count, sample in enumerate(samples, start=1):
        result = batch.snapshot(
            series=series,
            samples=samples,
            as_of=_CUTOFF,
            window_end=sample.end_at,
            parameters=parameters,
            metrics=_METRICS,
            complete_revision_set=True,
        )
        if result != incremental.advance(
            samples if count == 1 else (),
            as_of=_CUTOFF,
            window_end=sample.end_at,
            complete_revision_set=True,
        ):
            raise ValueError("batch and incremental snapshots disagree")
        digest.update(result.model_dump_json().encode())
        digest.update(b"\n")
        window = samples[max(count - _WINDOW, 0) : count]
        if count < _WINDOW:
            if any(
                feature.quality != "warm_up" or feature.value is not None
                for feature in result.features
            ):
                raise ValueError("unexpected warm-up outcome")
            continue
        values = [item.value for item in window if item.value is not None]
        if len(values) != _WINDOW:
            raise ValueError("manual feature window is missing values")
        last = values[-1]
        ordered = sorted(values)
        first_rank = ordered.index(last)
        last_rank = first_rank + ordered.count(last) - 1
        percentile = Decimal(first_rank + last_rank) / (2 * (_WINDOW - 1))
        total = sum(values, Decimal(0))
        expected = (total, total / _WINDOW, percentile)
        for feature, value in zip(result.features, expected, strict=True):
            if (
                feature.quality != "valid"
                or feature.value != value
                or feature.available_at != max(item.available_at for item in window)
                or feature.references != tuple(item.reference for item in window)
                or feature.valid_count != _WINDOW
            ):
                raise ValueError(f"{feature.metric_id} differs from manual feature and coverage")
            verified += 1
    return {
        "candles": len(samples),
        "snapshots": len(samples),
        "warm_up_snapshots": _WINDOW - 1,
        "verified_values": verified,
        "snapshots_sha256": digest.hexdigest(),
    }


def smoke(path: Path) -> dict[str, object]:
    bars, identity, before_commit = _read_snapshot(path)
    hidden = aggregate_candles(
        bars, source_timeframe="1m", timeframe="5m", open_at=_START, as_of=_BEFORE_COMMIT
    )
    if hidden.quality != "gap" or hidden.bar is not None or hidden.references:
        raise ValueError("the aggregate exposes evidence before the durable commit")
    reports = {}
    frames: tuple[tuple[Timeframe, int], ...] = (("1m", 1), ("5m", 5))
    with localcontext() as context:
        context.prec = 80
        for frame, minutes in frames:
            samples = _aggregate(bars, frame, minutes)
            series = identity.model_copy(update={"dataset": f"ohlcv:{frame}:final:close"})
            reports[frame] = _verify_features(samples, series, minutes * _SOURCE_STEP)
    return {
        "source_sha256": _SOURCE_HASH,
        "instrument": identity.instrument,
        "market": identity.market,
        "cutoff": _CUTOFF.isoformat(),
        "before_commit_cutoff": _BEFORE_COMMIT.isoformat(),
        "before_commit_rows": before_commit,
        "coverage_start": bars[0].open_at.isoformat(),
        "coverage_end": bars[-1].end_at.isoformat(),
        "features": _METRICS,
        "intervals": reports,
    }


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--snapshot", type=Path, default=_SNAPSHOT)
    print(json.dumps(smoke(parser.parse_args().snapshot), sort_keys=True))


if __name__ == "__main__":
    main()
