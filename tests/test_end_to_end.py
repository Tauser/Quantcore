"""One synthetic path from ingestion to the API: store, quality, evidence, paper, context."""

from datetime import date, timedelta
from decimal import Decimal as D
from pathlib import Path

import pytest
from httpx import ASGITransport, AsyncClient
from paper_support import BTC, FIVE, OPEN, T0, bar, make_engine

from quantcore.api import create_app
from quantcore.domain.ohlcv import OHLCVCandleV3
from quantcore.macro.contracts import Observation
from quantcore.macro.store import MacroStore
from quantcore.market_data.sqlite import SQLiteCandleStore
from quantcore.quantitative.contracts import SeriesId
from quantcore.quantitative.indicator_types import IndicatorBar
from quantcore.settings import ApiSettings, Settings
from quantcore.strategy.catalog import standard_evidence

pytestmark = [pytest.mark.anyio, pytest.mark.synthetic]

TOKEN = "synthetic-token-0123456789"


@pytest.fixture
def anyio_backend() -> str:
    return "asyncio"


def candle(item: IndicatorBar) -> OHLCVCandleV3:
    return OHLCVCandleV3.model_validate(
        {
            "key": {
                "venue": "synthetic",
                "market": "spot",
                "symbol": "BTC/USDT",
                "timeframe": "5m",
                "open_time": item.open_at,
            },
            "end_time": item.end_at,
            "open": item.open,
            "high": item.high,
            "low": item.low,
            "close": item.close,
            "volume": item.base_volume,
            "is_final": True,
            "event_at": None,
            "available_at": item.available_at,
            "clock_qualified": True,
            "provenance": {
                "source_symbol": "BTCUSDT",
                "resource": "/api/v3/klines",
                "transport": "rest",
                "collected_at": item.available_at,
            },
        }
    )


async def test_ingestion_to_api_keeps_the_same_numbers_and_the_same_rules(tmp_path: Path) -> None:
    bars = [bar(i) for i in range(0, 130)]
    # 1. ingestion: validated candles into the store
    store = SQLiteCandleStore(tmp_path / "candles.sqlite3")
    store.write_page([candle(b) for b in bars])
    stored = [r for r in store.read_series("synthetic", "spot", "BTC/USDT", "5m") if r.is_final]
    assert len(stored) == 130
    read = [
        IndicatorBar(
            open_at=r.key.open_time,
            end_at=r.end_time,
            available_at=r.end_time + timedelta(seconds=2),
            open=r.open,
            high=r.high,
            low=r.low,
            close=r.close,
            base_volume=r.volume,
            reference=f"synthetic:{r.key.open_time.isoformat()}",
        )
        for r in stored
    ]
    # 2. quality and 3. evidence from the stored bars
    assert all(b.open_at - a.open_at == FIVE for a, b in zip(read, read[1:], strict=False))
    series = SeriesId(
        venue="synthetic",
        market="spot",
        instrument="BTC/USDT",
        source="store",
        dataset="final-ohlcv-5m",
        version="1",
        unit="USDT",
    )
    evidence = standard_evidence(read[:100], series, FIVE, read[99].available_at)
    assert evidence and all(e.as_of <= read[99].available_at for e in evidence)
    # 4-5. strategy, risk and simulated execution on the same bars, in a paper account
    engine, clock = make_engine(tmp_path / "paper" / "acct.sqlite3")
    engine.seed(BTC, read[:60])
    for item in read[60:]:
        clock.now = item.available_at
        engine.ingest(BTC, item)
    ledger = len(engine.ledger.entries)
    assert ledger > 0 and engine.reconcile()["ok"] is True
    for order in engine.store.events("order"):
        assert order.payload["reduce_only"] or order.payload["risk_decision_id"]
    engine.close()
    while OPEN:
        OPEN.pop().close()
    # 6. context from a stored macro series
    macro = MacroStore(tmp_path / "data" / "macro" / "macro.sqlite3")
    macro.add(
        [
            Observation(
                series_id="SP500",
                period=date(2025, 11, 1),
                value=D(100),
                realtime_start=date(2025, 11, 2),
                realtime_end=date(9999, 12, 31),
            ),
            Observation(
                series_id="SP500",
                period=date(2025, 12, 1),
                value=D(110),
                realtime_start=date(2025, 12, 2),
                realtime_end=date(9999, 12, 31),
            ),
        ],
        T0,
    )
    macro.close()
    # 7. the API serves the same numbers
    settings = Settings(
        api=ApiSettings.model_validate(
            {
                "token": TOKEN,
                "data_dir": str(tmp_path / "data"),
                "candles_db": str(tmp_path / "candles.sqlite3"),
                "paper_dir": str(tmp_path / "paper"),
                "rate_per_second": 1000,
                "burst": 1000,
            }
        )
    )
    transport = ASGITransport(app=create_app(settings), client=("127.0.0.1", 1))
    headers = {"Authorization": f"Bearer {TOKEN}"}
    async with AsyncClient(
        transport=transport, base_url="http://127.0.0.1", headers=headers
    ) as http:
        page = (
            await http.get(
                "/api/v1/candles/synthetic/spot/BTC-USDT/5m",
                params={"limit": 500, "as_of": "2027-01-01T00:00:00Z"},
            )
        ).json()
        assert [D(i["close"]) for i in page["items"]] == [b.close for b in bars]
        status = (await http.get("/api/v1/paper/accounts/acct")).json()
        assert status["ledger_entries"] == ledger and status["simulated"] is True
        at = {"as_of": "2026-01-02T00:00:00Z"}
        context = (await http.get("/api/v1/context/BTC", params=at)).json()
        assert context["assessment"]["reading"] == "abstained"  # one family is not enough
        assert "macro" in context["assessment"]["covered"]
        report = (await http.get("/api/v1/reports/context/BTC", params=at)).json()
        assert report["source"] == "deterministic_fallback" and report["report"]["sections"]
