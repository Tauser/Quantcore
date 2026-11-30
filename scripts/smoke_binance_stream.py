"""Explicit online smoke of REST bootstrap and WebSocket finals in SQLite."""

import asyncio
import json
from dataclasses import asdict
from pathlib import Path
from tempfile import TemporaryDirectory

from quantcore.domain.ohlcv import OHLCVCandleV2
from quantcore.logging import create_logger
from quantcore.market_data.binance import BinanceError, BinanceSpotClient, SpotInterval
from quantcore.market_data.sqlite import SQLiteCandleStore
from quantcore.market_data.streaming import BinanceKlineCollector
from quantcore.market_data.websocket import KlineStream
from quantcore.settings import Settings


async def smoke() -> None:
    settings = Settings.from_env()
    logger = create_logger(settings.log_level)
    with TemporaryDirectory() as directory:
        path = Path(directory) / "stream.sqlite3"
        store = SQLiteCandleStore(path)
        async with BinanceSpotClient(settings.binance, logger) as client:
            async with asyncio.timeout(30):
                symbol = await client.resolve_symbol("BTC/USDT")
            stream = KlineStream(symbol, SpotInterval.parse("1m"))
            collector = BinanceKlineCollector(client, store, [stream], logger)
            stop = asyncio.Event()
            async with asyncio.TaskGroup() as group:
                group.create_task(collector.run(stop))
                try:
                    async with asyncio.timeout(95):
                        while True:
                            rows = store.read_series(*stream.series, limit=100)
                            transports = {row.provenance.transport for row in rows if row.is_final}
                            if transports == {"rest", "websocket"}:
                                break
                            await asyncio.sleep(0.5)
                except TimeoutError:
                    pass
                finally:
                    stop.set()
        rows = SQLiteCandleStore(path).read_series(*stream.series, limit=100)
        finals = [row for row in rows if row.is_final]
        assert {row.provenance.transport for row in finals} == {"rest", "websocket"}, (
            "did not persist both a REST final and an explicit WebSocket final"
        )
        assert len({row.key for row in rows}) == len(rows)
        websocket_finals = [
            row for row in finals if isinstance(row, OHLCVCandleV2) and row.event_at is not None
        ]
        assert websocket_finals
        sample = websocket_finals[-1]
        assert sample.event_at is not None
        print(
            json.dumps(
                {
                    "stream": stream.name,
                    "rows": len(rows),
                    "rest_finals": sum(row.provenance.transport == "rest" for row in finals),
                    "websocket_finals": len(websocket_finals),
                    "sample_open": sample.key.open_time.isoformat(),
                    "sample_event": sample.event_at.isoformat(),
                    "sample_received": sample.provenance.collected_at.isoformat(),
                    "sample_available": sample.available_at.isoformat(),
                    "metrics": asdict(collector.metrics),
                }
            )
        )


if __name__ == "__main__":
    try:
        asyncio.run(smoke())
    except (BinanceError, TimeoutError, AssertionError) as exc:
        raise SystemExit(str(exc) or type(exc).__name__) from None
