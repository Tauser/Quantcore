"""Live market routes of the panel against a synthetic exchange; no network."""

import asyncio
import json
import logging
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from datetime import UTC, datetime
from decimal import Decimal
from pathlib import Path
from typing import Any

import httpx
import pytest
from httpx import ASGITransport, AsyncClient

from quantcore.api import create_app
from quantcore.api.market import build_market_router
from quantcore.api.metrics import Metrics
from quantcore.market_data.binance import SpotInterval
from quantcore.market_data.futures_view import Liquidation, NoPerpetual
from quantcore.market_data.live_view import (
    AggressorTrade,
    BookView,
    LiveCandle,
    LiveMarket,
    Status,
)
from quantcore.settings import ApiSettings, BinanceSettings, Settings

pytestmark = [pytest.mark.anyio, pytest.mark.synthetic]

TOKEN = "synthetic-token-0123456789"
NOW = datetime(2026, 12, 1, 12, 0, 30, tzinfo=UTC)  # the client stamps real receipts
MINUTE = 60_000
OPEN_MS = int(NOW.timestamp() * 1000) // MINUTE * MINUTE


@pytest.fixture
def anyio_backend() -> str:
    return "asyncio"


def _row(opening: int, step: int = MINUTE) -> list[Any]:
    return [
        opening,
        "100.10",
        "101",
        "99",
        "100.5",
        "2.5",
        opening + step - 1,
        "250",
        3,
        "1",
        "100",
        "0",
    ]


def _futures(path: str, params: httpx.QueryParams) -> httpx.Response:
    if params["symbol"] != "BTCUSDT":
        return httpx.Response(400, json={"code": -1121})
    if path.endswith("premiumIndex"):
        premium = {
            "symbol": "BTCUSDT",
            "markPrice": "100.4",
            "indexPrice": "100.3",
            "lastFundingRate": "-0.0001",
            "nextFundingTime": OPEN_MS,
        }
        return httpx.Response(200, json=premium)
    if path.endswith("/openInterest"):
        return httpx.Response(200, json={"openInterest": "12.5"})
    if path.endswith("openInterestHist"):
        point = {"timestamp": OPEN_MS, "sumOpenInterest": "12", "sumOpenInterestValue": "1200"}
        return httpx.Response(200, json=[point])
    if path.endswith("fundingRate"):
        return httpx.Response(200, json=[{"fundingTime": OPEN_MS, "fundingRate": "0.0001"}])
    ratio = {
        "timestamp": OPEN_MS,
        "longShortRatio": "1.5",
        "longAccount": "0.6",
        "shortAccount": "0.4",
    }
    return httpx.Response(200, json=[ratio])


def exchange(seen: list[httpx.Request], status: int = 200) -> httpx.MockTransport:
    def handle(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        if status != 200:
            return httpx.Response(status, json={"msg": "synthetic-upstream-body"})
        path, params = request.url.path, request.url.params
        if request.url.host == "fapi.binance.com":
            return _futures(path, params)
        if path.endswith("exchangeInfo"):
            symbol = {
                "symbol": "BTCUSDT",
                "baseAsset": "BTC",
                "quoteAsset": "USDT",
                "status": "TRADING",
                "isSpotTradingAllowed": True,
            }
            return httpx.Response(200, json={"symbols": [symbol]})
        if path.endswith("klines"):
            start, end = int(params["startTime"]), int(params["endTime"])
            step = SpotInterval.parse(params["interval"]).duration_ms
            rows = [_row(t, step) for t in range(start, end + 1, step)]
            return httpx.Response(200, json=rows[: int(params["limit"])])
        if path.endswith("24hr"):
            assert json.loads(params.get("symbols", '["BTCUSDT"]')) == ["BTCUSDT"]
            ticker = {
                "symbol": "BTCUSDT",
                "lastPrice": "100.5",
                "priceChange": "-1.5",
                "priceChangePercent": "-1.47",
                "highPrice": "102",
                "lowPrice": "99",
                "volume": "10",
                "quoteVolume": "1000",
            }
            return httpx.Response(200, json=[ticker])
        if path.endswith("depth"):
            book = {"lastUpdateId": 7, "bids": [["100", "1"]], "asks": [["101", "2"]]}
            return httpx.Response(200, json=book)
        trade = {"id": 1, "price": "100", "qty": "0.5", "time": OPEN_MS, "isBuyerMaker": True}
        return httpx.Response(200, json=[trade])

    return httpx.MockTransport(handle)


def make_market(seen: list[httpx.Request], status: int = 200, **options: Any) -> LiveMarket:
    settings = BinanceSettings(max_retries=0, weight_per_minute=6000)
    return LiveMarket(
        settings,
        logging.getLogger("test"),
        transport=exchange(seen, status),
        now=lambda: NOW,
        **options,
    )


@asynccontextmanager
async def client(market: LiveMarket, **api: object) -> AsyncIterator[AsyncClient]:
    config = Settings(
        api=ApiSettings.model_validate(
            {"token": TOKEN, "rate_per_second": 1000, "burst": 1000} | api
        )
    )
    transport = ASGITransport(app=create_app(config, market=market), client=("127.0.0.1", 5000))
    async with AsyncClient(
        transport=transport,
        base_url="http://127.0.0.1",
        headers={"Authorization": f"Bearer {TOKEN}"},
    ) as http:
        yield http
    await market.close()


async def test_candles_end_with_the_forming_one_and_stay_exact_and_off_disk(
    tmp_path: Path,
) -> None:
    seen: list[httpx.Request] = []
    async with client(make_market(seen), data_dir=str(tmp_path)) as http:
        body = (await http.get("/api/v1/market/candles/BTC-USDT/1m?limit=3")).json()
        older = (
            await http.get(
                "/api/v1/market/candles/BTC-USDT/1m",
                params={"limit": 2, "before": body["items"][0]["open_at"]},
            )
        ).json()
    assert [c["final"] for c in body["items"]] == [True, True, False]
    assert body["items"][0]["open"] == "100.10"
    assert older["items"][-1]["end_at"] == body["items"][0]["open_at"]
    assert list(tmp_path.iterdir()) == []


async def test_watchlist_book_trades_and_symbols_are_served_as_text() -> None:
    seen: list[httpx.Request] = []
    async with client(make_market(seen)) as http:
        listed = (await http.get("/api/v1/market/symbols?quote=usdt&search=btc")).json()
        first = (await http.get("/api/v1/market/tickers?symbols=BTC-USDT")).json()
        await http.get("/api/v1/market/tickers?symbols=BTC-USDT")
        book = (await http.get("/api/v1/market/depth/BTC-USDT?limit=5")).json()
        trades = (await http.get("/api/v1/market/trades/BTC-USDT?limit=1")).json()
    assert listed == {"items": [{"symbol": "BTC-USDT", "base": "BTC", "quote": "USDT"}], "total": 1}
    assert first["items"][0]["symbol"] == "BTC-USDT"
    assert first["items"][0]["change_percent"] == "-1.47"
    assert book["bids"] == [["100", "1"]]
    assert trades["items"][0]["quantity"] == "0.5"
    paths = [r.url.path.rsplit("/", 1)[-1] for r in seen]
    assert paths.count("exchangeInfo") == 1 and paths.count("24hr") == 1  # both cached
    assert not any("authorization" in r.headers or "x-mbx-apikey" in r.headers for r in seen)


async def test_refusals_are_typed_and_the_token_is_required() -> None:
    seen: list[httpx.Request] = []
    async with client(make_market(seen)) as http:
        assert (await http.get("/api/v1/market/candles/XXX-USDT/1m")).status_code == 404
        assert (await http.get("/api/v1/market/candles/BTC-USDT/7m")).status_code == 422
        assert (await http.get("/api/v1/market/candles/BTCUSDT/1m")).status_code == 422
        assert (await http.get("/api/v1/market/depth/BTC-USDT?limit=7")).status_code == 422
        many = ",".join(["BTC-USDT"] * 21)
        assert (await http.get(f"/api/v1/market/tickers?symbols={many}")).status_code == 422
        for path in ("/api/v1/market/symbols", "/api/v1/events/market/BTC-USDT/1m"):
            assert (await http.get(path, headers={"Authorization": ""})).status_code == 401
    async with client(make_market(seen, status=500)) as http:
        response = await http.get("/api/v1/market/symbols")
        assert response.status_code == 502
        assert "synthetic-upstream-body" not in response.text


class _Socket:
    def __init__(self, frames: list[str]) -> None:
        self.frames, self.sent, self.closed = frames, [], False

    async def send(self, message: str) -> None:
        self.sent.append(message)

    async def recv(self) -> str:
        if self.frames:
            return self.frames.pop(0)
        await asyncio.sleep(3600)
        raise AssertionError("unreachable")


def _kline_frame() -> str:
    kline = {
        "t": OPEN_MS, "T": OPEN_MS + MINUTE - 1, "s": "BTCUSDT", "i": "1m", "f": 1, "L": 2,
        "o": "100", "c": "100.5", "h": "101", "l": "99", "v": "2", "n": 2, "x": False,
        "q": "200", "V": "1", "Q": "100",
    }  # fmt: skip
    data = {"e": "kline", "E": OPEN_MS + 1000, "s": "BTCUSDT", "k": kline}
    return json.dumps({"stream": "btcusdt@kline_1m", "data": data})


def _connector(socket: _Socket) -> Any:
    @asynccontextmanager
    async def open_socket() -> AsyncIterator[_Socket]:
        try:
            yield socket
        finally:
            socket.closed = True

    return open_socket


async def test_the_stream_reports_forming_candles_and_a_lost_connection() -> None:
    socket = _Socket(['{"result":null,"id":1}', _kline_frame(), "not json"])
    market = make_market([], connector=_connector(socket), reconnect_delay=3600)
    updates = market.stream(await market.symbol("BTC/USDT"), SpotInterval.parse("1m"))
    assert await anext(updates) == Status(True)
    candle = await anext(updates)
    assert isinstance(candle, LiveCandle) and candle.close == "100.5" and not candle.final
    assert await anext(updates) == Status(False)
    await updates.aclose()  # type: ignore[attr-defined]
    await market.close()


async def test_the_event_stream_frees_its_slot_and_closes_the_socket() -> None:
    socket = _Socket(['{"result":null,"id":1}', _kline_frame()])
    market = make_market([], connector=_connector(socket))
    metrics = Metrics()
    router = build_market_router(market, metrics, 1, heartbeat=0.01)
    endpoint = next(
        r.endpoint  # type: ignore[attr-defined]
        for r in router.routes
        if r.path.startswith("/events/")  # type: ignore[attr-defined]
    )

    class _Request:
        async def is_disconnected(self) -> bool:
            return False

    response = await endpoint(_Request(), "BTC-USDT", "1m")
    body = response.body_iterator
    chunks = [await anext(body) for _ in range(3)]
    assert chunks[0].startswith("event: status") and chunks[1].startswith("event: candle")
    assert chunks[2] == ": heartbeat\n\n"
    await body.aclose()
    assert socket.closed
    await market.close()


async def test_only_the_built_panel_files_are_served_without_a_token(tmp_path: Path) -> None:
    web = tmp_path / "dist"
    (web / "assets").mkdir(parents=True)
    (web / "index.html").write_text("<!doctype html>synthetic panel", encoding="utf-8")
    (web / "assets" / "index-a1.js").write_text("// synthetic", encoding="utf-8")
    (web / "assets" / "notes.txt").write_text("not served", encoding="utf-8")
    (tmp_path / "secret.js").write_text("not served", encoding="utf-8")
    market = make_market([])
    anonymous = {"Authorization": ""}
    async with client(market, web_dir=str(web)) as http:
        page = await http.get("/", headers=anonymous)
        assert page.status_code == 200 and "synthetic panel" in page.text
        assert "default-src 'self'" in page.headers["content-security-policy"]
        script = await http.get("/assets/index-a1.js", headers=anonymous)
        assert script.headers["content-type"].startswith("text/javascript")
        for path in (
            "/assets/notes.txt",
            "/assets/../secret.js",
            "/assets/%2e%2e/secret.js",
            "/index.html",
            "/api/v1/health",
        ):
            assert (await http.get(path, headers=anonymous)).status_code == 401, path
        assert (await http.post("/", headers=anonymous)).status_code == 401
        outside = {"Host": "attacker.example", **anonymous}
        assert (await http.get("/", headers=outside)).status_code == 403
    async with client(make_market([]), web_dir=str(tmp_path / "missing")) as http:
        assert (await http.get("/", headers=anonymous)).status_code == 401


async def test_indicators_come_from_the_research_engine_over_final_candles_only() -> None:
    async with client(make_market([])) as http:
        listed = (await http.get("/api/v1/market/indicators")).json()
        by_name = {i["name"]: i for i in listed}
        assert by_name["ema"]["overlay"] and not by_name["rsi"]["overlay"]
        assert "anchored_vwap" not in by_name
        path = "/api/v1/market/indicators/BTC-USDT/1m"
        body = (await http.get(f"{path}/sma?p=period:3&limit=1000")).json()
        # Every synthetic candle closes at 100.5, so the mean is exactly that.
        assert len(body["items"]) == 997  # 999 final candles minus the warm-up
        assert {Decimal(i["values"]["value"]) for i in body["items"]} == {Decimal("100.5")}
        assert body["items"][-1]["open_at"] < NOW.replace(second=0).isoformat()
        volatility = await http.get(f"{path}/realized_volatility")
        assert volatility.status_code == 200 and volatility.json()["items"]
        for query, status in (
            ("sma?p=period:0", 422),
            ("sma?p=period:201", 422),
            ("bollinger_bands?p=multiplier:sNaN", 422),
            ("sma?p=period:abc", 422),
            ("sma?p=length:3", 422),
            ("macd?p=fast:30", 422),
            ("anchored_vwap", 404),
            ("nope", 404),
        ):
            assert (await http.get(f"{path}/{query}")).status_code == status, query


async def test_derivatives_and_screener_are_observations_with_exact_text() -> None:
    seen: list[httpx.Request] = []
    async with client(make_market(seen)) as http:
        first = (await http.get("/api/v1/market/derivatives/BTC-USDT")).json()
        await http.get("/api/v1/market/derivatives/BTC-USDT")
        board = (await http.get("/api/v1/market/screener?sort=losers")).json()
        none = (await http.get("/api/v1/market/screener?min_volume=100000")).json()
    assert first["funding_rate"] == "-0.0001" and first["open_interest"] == "12.5"
    assert first["long_short"][0]["long"] == "0.6" and "ADR 0008" in first["note"]
    assert sum(r.url.host == "fapi.binance.com" for r in seen) == 5  # the second was cached
    assert [row["symbol"] for row in board["items"]] == ["BTC-USDT"] and none["items"] == []


async def test_the_flow_and_liquidation_streams_parse_the_wire() -> None:
    depth = {"lastUpdateId": 1, "bids": [["100", "1"]], "asks": [["101", "2"]]}
    trade = {"e": "aggTrade", "T": OPEN_MS, "p": "100", "q": "0.5", "m": True, "s": "BTCUSDT"}
    socket = _Socket(
        [
            '{"result":null,"id":1}',
            json.dumps({"stream": "btcusdt@depth20", "data": depth}),
            json.dumps({"stream": "btcusdt@aggTrade", "data": trade}),
        ]
    )
    order = {"s": "BTCUSDT", "S": "SELL", "ap": "99.5", "z": "2", "T": OPEN_MS}
    forced = _Socket(
        [json.dumps({"stream": "btcusdt@forceOrder", "data": {"e": "forceOrder", "o": order}})]
    )
    urls: list[str] = []

    def futures_connector(url: str) -> Any:
        urls.append(url)
        return _connector(forced)()

    market = make_market([], connector=_connector(socket), futures_connector=futures_connector)
    flow = market.flow(await market.symbol("BTC/USDT"))
    assert await anext(flow) == Status(True)
    assert await anext(flow) == BookView([["100", "1"]], [["101", "2"]])
    sale = await anext(flow)
    assert isinstance(sale, AggressorTrade) and sale.buyer_is_maker and sale.quantity == "0.5"
    liquidations = market.futures.liquidations("BTCUSDT")
    assert await anext(liquidations) is True
    event = await anext(liquidations)
    assert isinstance(event, Liquidation) and (event.side, event.price) == ("SELL", "99.5")
    assert urls == ["wss://fstream.binance.com/market/stream?streams=btcusdt@forceOrder"]
    await flow.aclose()  # type: ignore[attr-defined]
    await liquidations.aclose()  # type: ignore[attr-defined]
    await market.close()


async def test_a_pair_without_a_perpetual_is_not_found() -> None:
    market = make_market([])
    with pytest.raises(NoPerpetual):
        await market.futures.summary("XXXUSDT")
    await market.close()


async def test_regimes_use_the_research_classifiers_and_the_calendar_is_versioned() -> None:
    async with client(make_market([])) as http:
        body = (await http.get("/api/v1/market/regimes/BTC-USDT")).json()
        calendar = (await http.get("/api/v1/calendar")).json()
    assert [t["timeframe"] for t in body["timeframes"]] == ["15m", "1h", "4h", "1d"]
    assert "not a forecast" in body["note"]
    assert {e["exchange"] for e in calendar["exchanges"]} and calendar["crypto_sessions"]


async def test_an_unknown_pair_does_not_take_the_other_quotes_with_it() -> None:
    async with client(make_market([])) as http:
        body = (await http.get("/api/v1/market/tickers?symbols=BTC-USDT,GONE-USDT")).json()
        empty = (await http.get("/api/v1/market/tickers?symbols=GONE-USDT")).json()
    assert [i["symbol"] for i in body["items"]] == ["BTC-USDT"]
    assert body["unknown"] == ["GONE-USDT"] and empty["items"] == []
