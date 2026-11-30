"""Explicit online smoke test against Binance Spot, outside the default gate."""

import asyncio
import json
from datetime import UTC, datetime, timedelta
from pathlib import Path
from tempfile import TemporaryDirectory

from quantcore.logging import create_logger
from quantcore.market_data.binance import BASE_URL, BinanceError, BinanceSpotClient
from quantcore.market_data.ingestion import collect_candles
from quantcore.market_data.sqlite import SQLiteCandleStore
from quantcore.settings import Settings


async def smoke() -> None:
    settings = Settings.from_env()
    logger = create_logger(settings.log_level)
    start = datetime(2024, 1, 1, tzinfo=UTC)
    end = start + timedelta(minutes=5)
    with TemporaryDirectory() as directory:
        path = Path(directory) / "smoke.sqlite3"
        store = SQLiteCandleStore(path)
        async with BinanceSpotClient(settings.binance, logger) as client:
            symbols = await client.list_symbols()
            assert any(
                symbol.source_symbol == "BTCUSDT" and symbol.canonical_symbol == "BTC/USDT"
                for symbol in symbols
            ), "BTC/USDT was absent from the tradable Spot catalog"
            first = await collect_candles(client, store, "BTC/USDT", "1m", start, end, page_size=2)
            second = await collect_candles(client, store, "BTCUSDT", "1m", start, end, page_size=2)
        rows = SQLiteCandleStore(path).read_series("binance", "spot", "BTC/USDT", "1m")
        assert first.pages == second.pages == 3
        assert first.persistence.inserted == second.persistence.unchanged == len(rows) == 5
        assert second.persistence.inserted == second.persistence.updated == 0
        assert first.stale is False and second.stale is False
        assert not first.gaps and not second.gaps
        for index, row in enumerate(rows):
            assert row.is_final and row.key.open_time == start + timedelta(minutes=index)
            assert row.provenance.resource == "/api/v3/klines"
        print(
            json.dumps(
                {
                    "source": BASE_URL,
                    "as_of": second.as_of.isoformat(),
                    "exchange_time": second.exchange_time.isoformat(),
                    "tradable_symbols": len(symbols),
                    "symbol": first.symbol,
                    "timeframe": first.timeframe,
                    "start": start.isoformat(),
                    "end_exclusive": end.isoformat(),
                    "pages_per_collection": first.pages,
                    "inserted": first.persistence.inserted,
                    "unchanged_on_replay": second.persistence.unchanged,
                    "persisted_final_candles": len(rows),
                    "gap_ranges": len(second.gaps),
                    "stale": second.stale,
                }
            )
        )


if __name__ == "__main__":
    try:
        asyncio.run(smoke())
    except BinanceError as exc:
        raise SystemExit(str(exc)) from None
