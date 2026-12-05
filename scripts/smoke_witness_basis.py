"""Observe and independently verify real frozen USD-M mark/index price basis."""

import json
import sqlite3
import tempfile
from contextlib import closing
from datetime import datetime
from decimal import Decimal, localcontext
from hashlib import sha256
from pathlib import Path

from smoke_witness_populations import _SOURCE_HASHES, _copy_snapshot, _sample_clock

from quantcore.domain.futures import FuturesObservation, IndexPrice, MarkPrice
from quantcore.market_data.clock import ClockMonitor
from quantcore.market_data.futures_multi_witness import (
    FuturesMultiSeriesWitness,
    observe_futures_populations,
)
from quantcore.market_data.futures_sqlite import SQLiteFuturesStore
from quantcore.market_data.witnessed_basis import WitnessedPriceBasis

_OUTPUT = Path(".artifacts/audit-2.5/witness-basis")
_SOURCE = "stream.sqlite"


def _check_snapshot(
    path: Path, symbol: str, store: SQLiteFuturesStore, clock: ClockMonitor
) -> tuple[WitnessedPriceBasis, dict[datetime, tuple[Decimal, Decimal]]]:
    with closing(sqlite3.connect(path)) as db:
        rows = db.execute(
            """
            SELECT m.observation, i.observation FROM futures_series_v1 AS m
            JOIN futures_series_v1 AS i ON i.symbol = m.symbol AND i.event_key = m.event_key
            WHERE m.symbol = ? AND m.series = 'mark_price' AND i.series = 'index_price'
            """,
            (symbol,),
        ).fetchall()
    expected = {}
    for mark_raw, index_raw in rows:
        mark = FuturesObservation.model_validate_json(mark_raw)
        index = FuturesObservation.model_validate_json(index_raw)
        if (
            not isinstance(mark.data, MarkPrice)
            or not isinstance(index.data, IndexPrice)
            or mark.event_at is None
            or mark.event_at != index.event_at
            or mark.event_at in expected
        ):
            raise ValueError("unexpected pair in frozen USD-M snapshot")
        expected[mark.event_at] = (mark.data.price, index.data.price)
    if len(expected) != 59:
        raise ValueError(f"unexpected frozen pair count for {symbol}")
    instrument = FuturesObservation.model_validate_json(rows[0][0]).instrument
    witness = observe_futures_populations(
        store, instrument=instrument, series=("mark_price", "index_price"), clock=clock
    )
    result = WitnessedPriceBasis.calculate(witness)
    if {point.event_at for point in result.points} != expected.keys() or len(result.points) != 59:
        raise ValueError("witnessed result does not cover the expected event pairs")
    return result, expected


def main() -> None:
    _OUTPUT.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory() as temp:
        path = _copy_snapshot(_SOURCE, Path(temp))
        store = SQLiteFuturesStore(path)
        clock = _sample_clock()
        if clock.sample is None:
            raise ValueError("missing USD-M clock sample")
        for symbol in ("BTCUSDT", "ETHUSDT"):
            result, expected = _check_snapshot(path, symbol, store, clock)
            with localcontext() as ctx:
                ctx.prec = 80
                for point in result.points:
                    mark, index = expected[point.event_at]
                    delta = mark - index
                    if (
                        point.absolute != delta
                        or abs(point.bps - 10_000 * delta / index) >= Decimal("1e-40")
                        or point.available_at != result.witness.observed_at
                    ):
                        raise ValueError("independent basis formula or availability check failed")
            receipt = _OUTPUT / f"{result.witness.sha256}.json"
            receipt.write_text(result.witness.model_dump_json(), encoding="utf-8")
            restored = FuturesMultiSeriesWitness.model_validate_json(receipt.read_bytes())
            if (
                WitnessedPriceBasis.reproduce(
                    restored, witness_sha256=result.witness.sha256, points=result.points
                )
                != result
            ):
                raise ValueError("persisted basis witness did not replay")
            print(
                json.dumps(
                    {
                        "symbol": symbol,
                        "pairs": len(result.points),
                        "first_event": result.points[0].event_at.isoformat(),
                        "last_event": result.points[-1].event_at.isoformat(),
                        "observed_at": result.witness.observed_at.isoformat(),
                        "clock_quality": result.witness.clock_quality,
                        "clock_offset_ms": clock.sample.offset_ms,
                        "clock_uncertainty_ms": clock.sample.uncertainty_ms,
                        "eligibility": result.eligibility,
                        "source_sha256": _SOURCE_HASHES[_SOURCE],
                        "receipt_sha256": restored.sha256,
                        "file_sha256": sha256(receipt.read_bytes()).hexdigest(),
                        "path": receipt.as_posix(),
                    }
                )
            )


if __name__ == "__main__":
    main()
