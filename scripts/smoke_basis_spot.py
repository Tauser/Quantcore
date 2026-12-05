"""Verify a conflict-free frozen Spot/Futures basis snapshot."""

import hashlib
import sqlite3
from contextlib import closing
from datetime import UTC, datetime, timedelta
from decimal import Decimal, localcontext
from pathlib import Path

from quantcore.domain.futures import FuturesCandle
from quantcore.market_data.futures_sqlite import SQLiteFuturesStore
from quantcore.market_data.sqlite import SQLiteCandleStore
from quantcore.quantitative.contracts import Sample, SeriesId
from quantcore.quantitative.derivatives_basis import price_basis

SPOT = Path(".artifacts/audit-2.4/spot.sqlite")
FUTURES = Path(".artifacts/audit-2.4/basis-futures.sqlite")
HASHES = (
    "12528702f5efed45fb4ea16c96b4ea08fc959673ecb3a48e82b872a41ea7a8e5",
    "22a5afbfae765399d40504265548eb045acbf63d08610e844de7f79947504c1c",
)


def main() -> None:
    for path, expected in zip((SPOT, FUTURES), HASHES, strict=True):
        if hashlib.sha256(path.read_bytes()).hexdigest() != expected:
            raise ValueError("snapshot differs from the qualified frozen sample")
        with closing(sqlite3.connect(path.resolve().as_uri() + "?mode=ro", uri=True)) as db:
            if db.execute("PRAGMA integrity_check").fetchone() != ("ok",):
                raise ValueError("SQLite integrity failure")
    with closing(sqlite3.connect(SPOT)) as db:
        if db.execute("SELECT count(*) FROM candle_conflicts").fetchone()[0]:
            raise ValueError("Spot conflict exists in frozen sample")
        if db.execute("SELECT count(*) FROM candle_final_revisions_v1").fetchone()[0]:
            raise ValueError("Spot revision exists in frozen sample")
    cutoff = datetime.now(UTC)
    spot = SQLiteCandleStore(SPOT).candle_evidence(
        ("binance", "spot", "BTC/USDT", "1m"), as_of=cutoff, limit=100
    )
    future = SQLiteFuturesStore(FUTURES).audit_series_as_of("BTCUSDT", "ohlcv:1m:final", cutoff)
    if len(spot) != 40 or len(future) != 40:
        raise ValueError("basis samples lack expected coverage")
    by_end = {row.data.end_at: row for row in future if isinstance(row.data, FuturesCandle)}
    spot_id = SeriesId(
        venue="binance",
        market="spot",
        instrument="BTCUSDT",
        source="spot",
        dataset="close-1m",
        version="1",
        unit="USDT",
    )
    future_id = spot_id.model_copy(update={"market": "usd-m-futures", "source": "usd-m"})
    checked = 0
    for candle, commit, quality in spot:
        other = by_end.get(candle.end_time)
        if quality != "qualified" or commit is None or other is None or other.committed_at is None:
            raise ValueError("basis evidence is unavailable")
        assert isinstance(other.data, FuturesCandle)
        lhs = Sample(
            end_at=other.data.end_at,
            available_at=other.committed_at,
            value=other.data.close,
            reference=f"future:{other.data.open_at.isoformat()}",
        )
        rhs = Sample(
            end_at=candle.end_time,
            available_at=commit,
            value=candle.close,
            reference=f"spot:{candle.key.open_time.isoformat()}",
        )
        result = price_basis(future_id, spot_id, lhs, rhs, as_of=cutoff, tolerance=timedelta(0))
        with localcontext() as ctx:
            ctx.prec = 80
            assert result.absolute == other.data.close - candle.close
            expected = 10000 * (other.data.close - candle.close) / candle.close
            assert abs(result.bps - expected) < Decimal("1e-40")
        checked += 1
    print(f"BTCUSDT paired={checked} cutoff={cutoff.isoformat()} spot_conflicts=0 revisions=0")


if __name__ == "__main__":
    main()
