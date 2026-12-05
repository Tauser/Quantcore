"""Replay real frozen USD-M ratio populations and sampled liquidation observations."""

import json
import sqlite3
import tempfile
from contextlib import closing
from datetime import UTC, datetime, timedelta
from decimal import Decimal, localcontext
from hashlib import sha256
from pathlib import Path
from time import monotonic

import httpx

from quantcore.domain.futures import FuturesObservation, Liquidation, LongShortRatio
from quantcore.market_data.clock import ClockMonitor, ClockOptions
from quantcore.market_data.futures_sqlite import SQLiteFuturesStore
from quantcore.market_data.futures_witness import FuturesSeriesWitness, observe_futures_series
from quantcore.market_data.futures_witness_store import SQLiteFuturesWitnessStore
from quantcore.market_data.witnessed_liquidations import WitnessedLiquidations
from quantcore.market_data.witnessed_ratio import WitnessedRatio

_SOURCE = Path(".artifacts/audit-2.4")
_OUTPUT = Path(".artifacts/audit-2.5/witness-populations")
_SOURCE_HASHES = {
    "ratios.sqlite": "f34fa65a397942262ad49eda4f751176ea1dece40c95cdf4bc5094315fbaedd1",
    "stream.sqlite": "34a7eab3573b1d46417575a1dd81728f4b14895231f91c4d999a4fb52577228b",
}
_CLOCK_URL = "https://fapi.binance.com/fapi/v1/time"
_SYMBOLS = ("BTCUSDT", "ETHUSDT")
_POPULATIONS = ("global_accounts", "top_accounts", "top_positions")
_PERCENTILE = Decimal(50)


def _copy_snapshot(name: str, temp: Path) -> Path:
    data = (_SOURCE / name).read_bytes()
    if sha256(data).hexdigest() != _SOURCE_HASHES[name]:
        raise ValueError(f"unexpected SHA-256 for {name}")
    path = temp / name
    path.write_bytes(data)
    with closing(sqlite3.connect(path)) as db:
        if db.execute("PRAGMA integrity_check").fetchall() != [("ok",)]:
            raise ValueError(f"SQLite integrity failure in {name}")
    return path


def _sample_clock() -> ClockMonitor:
    clock = ClockMonitor(ClockOptions(), lambda: datetime.now(UTC), monotonic)
    _, start = clock.read()
    response = httpx.get(_CLOCK_URL, timeout=10)
    received, end = clock.read()
    response.raise_for_status()
    value = response.json()["serverTime"]
    if type(value) is not int:
        raise ValueError("invalid USD-M server timestamp")
    exchange = datetime(1970, 1, 1, tzinfo=UTC) + timedelta(milliseconds=value)
    if clock.jumps:
        raise ValueError("wall clock jumped during USD-M probe")
    clock.observe(exchange, received, (end - start) * 1000, end)
    status = clock.status(end)
    if status.health != "healthy":
        raise ValueError(f"USD-M clock probe failed qualification: {status.reason}")
    return clock


def _observe(
    path: Path, symbol: str, series: str, expected_count: int, clock: ClockMonitor
) -> FuturesSeriesWitness:
    table = "futures_liquidations_v1" if series == "liquidation" else "futures_series_v1"
    with closing(sqlite3.connect(path)) as db:
        rows = db.execute(
            f"SELECT observation, committed_at FROM {table} WHERE symbol = ? AND series = ? "
            "ORDER BY event_key, committed_at, fingerprint, source, temporal_status",
            (symbol, series),
        ).fetchall()
    if len(rows) != expected_count or any(stamp is None for _, stamp in rows):
        raise ValueError(f"unexpected durable rows for {symbol}/{series}")
    original = tuple(
        FuturesObservation.model_validate_json(raw).model_copy(
            update={"committed_at": datetime.fromisoformat(stamp)}
        )
        for raw, stamp in rows
    )
    witness = observe_futures_series(
        SQLiteFuturesStore(path),
        instrument=original[0].instrument,
        series=series,
        clock=clock,
        capture_barrier=True,
    )
    if witness.clock_quality != "qualified" or witness.barrier is None:
        raise ValueError(f"unqualified local witness for {symbol}/{series}")
    if witness.variants != original:
        raise ValueError(f"witness differs from the frozen rows for {symbol}/{series}")
    return witness


def _ratio(witness: FuturesSeriesWitness, receipts: SQLiteFuturesWitnessStore) -> dict[str, object]:
    result = WitnessedRatio.calculate(witness, percentile=_PERCENTILE)
    feature = result.result
    values = [row.data.ratio for row in witness.variants if isinstance(row.data, LongShortRatio)]
    with localcontext() as ctx:
        ctx.prec = 80
        mean = sum(values, Decimal(0)) / len(values)
        middle = len(values) // 2
        ordered = sorted(values)
        median = (ordered[middle - 1] + ordered[middle]) / 2
        if abs(feature.mean - mean) >= Decimal("1e-40") or feature.percentile != median:
            raise ValueError("independent ratio mean or median check failed")
    if (
        feature.count != len(witness.variants)
        or feature.ratio != values[-1]
        or feature.available_at != witness.observed_at
        or WitnessedRatio.reproduce(
            result.receipt(), receipts, percentile=_PERCENTILE, result=feature
        )
        != result
    ):
        raise ValueError("ratio count, availability or replay check failed")
    return {"count": feature.count, "mean": str(feature.mean), "median": str(feature.percentile)}


def _liquidations(
    witness: FuturesSeriesWitness, receipts: SQLiteFuturesWitnessStore
) -> dict[str, object]:
    times = [row.event_at for row in witness.variants if row.event_at is not None]
    data = [row.data for row in witness.variants if isinstance(row.data, Liquidation)]
    start, end = min(times), max(times) + timedelta(microseconds=1)
    result = WitnessedLiquidations.calculate(witness, start=start, end=end)
    feature = result.feature
    with localcontext() as ctx:
        ctx.prec = 80
        buy = sum(item.filled_base for item in data if item.order_side == "BUY")
        sell = sum(item.filled_base for item in data if item.order_side == "SELL")
        quote = sum(item.filled_base * item.average_price for item in data)
    if (
        feature.coverage != "sampled"
        or feature.count != len(witness.variants)
        or feature.available_at != witness.observed_at
        or (feature.buy_executed_base, feature.sell_executed_base) != (buy, sell)
        or feature.estimated_quote_notional != quote
        or WitnessedLiquidations.reproduce(witness.sha256, feature=feature, store=receipts)
        != result
    ):
        raise ValueError("liquidation quantities, availability or replay check failed")
    return {
        "count": feature.count,
        "coverage": feature.coverage,
        "start": start.isoformat(),
        "end": end.isoformat(),
        "buy_executed_base": str(feature.buy_executed_base),
        "sell_executed_base": str(feature.sell_executed_base),
        "estimated_quote_notional": str(feature.estimated_quote_notional),
    }


def main() -> None:
    receipts_path = _OUTPUT / "witnesses.sqlite"
    receipts = SQLiteFuturesWitnessStore(receipts_path)
    results = []
    with tempfile.TemporaryDirectory() as temp:
        paths = {name: _copy_snapshot(name, Path(temp)) for name in _SOURCE_HASHES}
        with closing(sqlite3.connect(paths["stream.sqlite"])) as db:
            if db.execute(
                "SELECT symbol, count(*) FROM futures_liquidations_v1 GROUP BY symbol"
            ).fetchall() != [("BTCUSDT", 2)]:
                raise ValueError("unexpected liquidation populations in frozen sample")
        clock = _sample_clock()
        populations = [
            ("ratios.sqlite", symbol, f"long_short:{population}:5m", 24)
            for symbol in _SYMBOLS
            for population in _POPULATIONS
        ]
        populations.append(("stream.sqlite", "BTCUSDT", "liquidation", 2))
        for name, symbol, series, count in populations:
            witness = _observe(paths[name], symbol, series, count, clock)
            receipts.save(witness)
            if receipts.save(witness) or receipts.get(witness.sha256) != witness:
                raise ValueError("receipt readback or idempotency failure")
            metrics = (
                _liquidations(witness, receipts)
                if series == "liquidation"
                else _ratio(witness, receipts)
            )
            results.append(
                {
                    "source": name,
                    "symbol": symbol,
                    "series": series,
                    "observed_at": witness.observed_at.isoformat(),
                    "clock_quality": witness.clock_quality,
                    "witness_sha256": witness.sha256,
                    **metrics,
                }
            )
    sample = clock.sample
    if sample is None:
        raise ValueError("missing USD-M clock sample")
    report = {
        "sources": _SOURCE_HASHES,
        "receipts": receipts_path.as_posix(),
        "clock_url": _CLOCK_URL,
        "clock_scope": "locally observed, research only",
        "clock_exchange_at": sample.exchange_at.isoformat(),
        "clock_offset_ms": sample.offset_ms,
        "clock_uncertainty_ms": sample.uncertainty_ms,
        "eth_liquidations_observed": 0,
        "results": results,
    }
    output = json.dumps(report, indent=2)
    report_path = _OUTPUT / (sha256(output.encode()).hexdigest() + ".json")
    report_path.write_bytes(output.encode())
    print(output)
    print(f"Report: {report_path.as_posix()}")


if __name__ == "__main__":
    main()
