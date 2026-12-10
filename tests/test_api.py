"""In-process checks of the loopback API: access control, errors, routes and event streams."""

import json
import sqlite3
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager, closing
from datetime import UTC, date, datetime, timedelta
from decimal import Decimal as D
from pathlib import Path

import pytest
from httpx import ASGITransport, AsyncClient
from paper_support import BTC, OPEN, bar, make_engine

from quantcore.api import create_app
from quantcore.api.__main__ import main as serve
from quantcore.api.security import TokenBucket, host_name, request_id
from quantcore.macro.contracts import Observation
from quantcore.macro.store import MacroStore
from quantcore.news.contracts import Item
from quantcore.news.store import NewsStore
from quantcore.onchain.chain import ChainStore
from quantcore.onchain.contracts import BlockHeader, ObservedBlock
from quantcore.settings import ApiSettings, Settings

pytestmark = pytest.mark.anyio

TOKEN = "synthetic-token-0123456789"
AUTH = {"Authorization": f"Bearer {TOKEN}"}
T = datetime(2026, 12, 9, 12, tzinfo=UTC)


@pytest.fixture
def anyio_backend() -> str:
    return "asyncio"


@pytest.fixture(autouse=True)
def _close_stores() -> AsyncIterator[None]:
    yield  # type: ignore[misc]
    while OPEN:
        OPEN.pop().close()


def settings(**api: object) -> Settings:
    base: dict[str, object] = {"token": TOKEN, "rate_per_second": 1000, "burst": 1000}
    return Settings(api=ApiSettings.model_validate(base | api), log_level="INFO")


@asynccontextmanager
async def client(
    config: Settings, *, peer: str = "127.0.0.1", base: str = "http://127.0.0.1", **app: object
) -> AsyncIterator[AsyncClient]:
    transport = ASGITransport(app=create_app(config, **app), client=(peer, 5000))  # type: ignore[arg-type]
    async with AsyncClient(transport=transport, base_url=base, headers=AUTH) as http:
        yield http


# --- access control ---------------------------------------------------------------------------


@pytest.mark.synthetic
async def test_every_route_needs_the_token_and_the_failure_is_closed() -> None:
    async with client(settings()) as http:
        assert (await http.get("/api/v1/health")).json() == {"status": "ok"}
        for headers in (
            {"Authorization": ""},
            {"Authorization": "Bearer wrong-token-wrong"},
            {"Authorization": f"Basic {TOKEN}"},
            {"Authorization": TOKEN},
        ):
            for path in ("/api/v1/health", "/api/v1/openapi.json", "/api/v1/metrics", "/nope"):
                response = await http.get(path, headers=headers)
                assert response.status_code == 401, (path, headers)
                assert response.json()["error"]["code"] == "unauthorized"
                assert response.headers["www-authenticate"] == "Bearer"
    for bad in (None, "short"):
        async with client(settings(token=bad)) as http:
            response = await http.get("/api/v1/health")
            assert response.status_code == 503
            assert response.json()["error"]["code"] == "auth_not_configured"


@pytest.mark.synthetic
async def test_only_loopback_peers_and_hosts_are_served_and_no_cors_is_offered() -> None:
    async with client(settings(), peer="10.0.0.7") as http:
        assert (await http.get("/api/v1/health")).status_code == 403
    async with client(settings(), base="http://attacker.example") as http:
        assert (await http.get("/api/v1/health")).status_code == 403  # DNS rebinding
    async with client(settings(), base="http://localhost:8000") as http:
        response = await http.get("/api/v1/health", headers={"Origin": "http://evil.example"})
        assert response.status_code == 200
        assert "access-control-allow-origin" not in response.headers
    async with client(settings(), peer="::1", base="http://[::1]:8000") as http:
        assert (await http.get("/api/v1/health")).status_code == 200
    assert host_name("[::1]:80") == "::1" and host_name("127.0.0.1:1") == "127.0.0.1"
    assert request_id("abc-1") == "abc-1" and request_id("bad id\n") != "bad id\n"


@pytest.mark.synthetic
async def test_the_rate_limit_refuses_bursts_and_refills() -> None:
    now = [0.0]
    bucket = TokenBucket(1, 2, clock=lambda: now[0])
    assert [bucket.take(), bucket.take(), bucket.take()] == [True, True, False]
    now[0] = 1.5
    assert bucket.take() is True
    async with client(settings(rate_per_second=0.001, burst=2)) as http:
        statuses = [(await http.get("/api/v1/health")).status_code for _ in range(3)]
        assert statuses == [200, 200, 429]


@pytest.mark.synthetic
async def test_the_contract_is_read_only_and_documented() -> None:
    async with client(settings()) as http:
        spec = (await http.get("/api/v1/openapi.json")).json()
        paths = spec["paths"]
        assert {
            "/api/v1/health",
            "/api/v1/candles/{venue}/{market}/{symbol}/{timeframe}",
            "/api/v1/events/paper/{account}",
            "/api/v1/context/{asset}",
        } <= set(paths)
        for methods in paths.values():
            assert set(methods) == {"get"}  # nothing can create, change or send anything
        for path in ("/docs", "/redoc", "/openapi.json", "/api/v1/docs", "/api/v1/health/"):
            assert (await http.get(path)).status_code == 404
        post = await http.post("/api/v1/health")
        assert post.status_code == 405 and "GET" in post.headers["allow"]
        for path in ("/api/v1/orders", "/api/v1/paper/accounts/x/orders"):
            assert (await http.get(path)).status_code == 404


@pytest.mark.synthetic
async def test_errors_and_logs_reflect_neither_input_nor_token(
    capsys: pytest.CaptureFixture[str],
) -> None:
    app = create_app(settings())

    @app.get("/synthetic/failure")
    def raise_exception(value: str) -> None:
        raise RuntimeError(value)

    sentinel = "synthetic-private-value"
    transport = ASGITransport(app=app, client=("127.0.0.1", 1))
    async with AsyncClient(transport=transport, base_url="http://127.0.0.1", headers=AUTH) as http:
        invalid = await http.get("/api/v1/macro/cpi-all-items", params={"limit": sentinel})
        assert invalid.status_code == 422 and sentinel not in invalid.text
        failure = await http.get("/synthetic/failure", params={"value": sentinel})
        assert failure.status_code == 500 and sentinel not in failure.text
        assert failure.json()["error"]["code"] == "internal_error"
        await http.get(f"/api/v1/health?token={sentinel}")
    logs = capsys.readouterr().err
    assert sentinel not in logs and TOKEN not in logs
    events = [json.loads(line) for line in logs.splitlines()]
    requests = [e["fields"] for e in events if e["event"] == "http_request"]
    assert all(set(f) == {"request_id", "method", "route", "status", "ms"} for f in requests)


# --- datasets ----------------------------------------------------------------------------------


def candle_db(path: Path) -> None:
    with closing(sqlite3.connect(path)) as db, db:
        db.execute(
            "CREATE TABLE candles (venue TEXT, market TEXT, symbol TEXT, timeframe TEXT, "
            "open_time TEXT, observation TEXT, "
            "PRIMARY KEY (venue, market, symbol, timeframe, open_time))"
        )
        for index in range(5):
            opened = T + timedelta(minutes=5 * index)
            body = {
                "key": {"open_time": opened.isoformat()},
                "end_time": (opened + timedelta(minutes=5)).isoformat(),
                "open": "100.10",
                "high": "101",
                "low": "99",
                "close": "100.5",
                "volume": "3",
                "is_final": index != 4,
            }
            db.execute(
                "INSERT INTO candles VALUES ('binance','spot','BTC/USDT','5m',?,?)",
                (opened.isoformat(), json.dumps(body)),
            )


@pytest.mark.synthetic
async def test_candles_are_paginated_causal_and_exact(tmp_path: Path) -> None:
    candle_db(tmp_path / "c.sqlite3")
    url = "/api/v1/candles/binance/spot/BTC-USDT/5m"
    async with client(settings(candles_db=str(tmp_path / "c.sqlite3"))) as http:
        first = (await http.get(url, params={"limit": 2, "as_of": "2027-01-01T00:00:00Z"})).json()
        assert [i["close"] for i in first["items"]] == ["100.5", "100.5"]
        assert first["items"][0]["open"] == "100.10" and first["next_cursor"]
        second = (
            await http.get(
                url,
                params={
                    "limit": 2,
                    "cursor": first["next_cursor"],
                    "as_of": "2027-01-01T00:00:00Z",
                },
            )
        ).json()
        assert second["items"][0]["open_time"] > first["items"][-1]["open_time"]
        early = (
            await http.get(url, params={"as_of": (T + timedelta(minutes=10)).isoformat()})
        ).json()
        assert len(early["items"]) == 2 and early["next_cursor"] is None  # no look-ahead
        for bad in (
            {"limit": 501},
            {"limit": 0},
            {"cursor": "!!"},
            {"as_of": "2026-01-01T00:00:00"},
        ):
            assert (await http.get(url, params=bad)).status_code == 422, bad
        quality = (await http.get("/api/v1/quality/candles/binance/spot/BTC-USDT/5m")).json()
        assert quality["stored"] == 5 and quality["completeness"] == "unknown"
        assert (await http.get("/api/v1/candles/binance/spot/BTCUSDT/5m")).status_code == 422
        assert (await http.get("/api/v1/candles/binance/spot/ETH-USDT/5m")).json()["items"] == []


@pytest.mark.synthetic
async def test_what_is_not_held_is_unavailable_and_never_invented(tmp_path: Path) -> None:
    async with client(settings(data_dir=str(tmp_path))) as http:
        for path in (
            "trades",
            "book",
            "derivatives",
            "experiments",
            "paper/accounts",
            "candles/binance/spot/BTC-USDT/5m",
            "macro/cpi-all-items",
            "onchain/blocks",
            "onchain/metrics",
            "news",
        ):
            response = await http.get(f"/api/v1/{path}")
            assert response.status_code == 503, path
            assert response.json()["error"]["code"] == "dataset_unavailable"
        ready = {d["name"]: d["available"] for d in (await http.get("/api/v1/ready")).json()}
        assert not any(ready.values())
        catalog = (await http.get("/api/v1/catalog")).json()
        assert "cpi-all-items" in catalog["macro"] and "trend-following" in catalog["strategies"]
        context = (await http.get("/api/v1/context/BTC")).json()
        assert context["assessment"]["reading"] == "abstained"
        assert {"macro store", "news store", "onchain store"} <= set(context["absent"])
        report = (await http.get("/api/v1/reports/context/BTC", params={"language": "en"})).json()
        assert report["source"] == "deterministic_fallback" and report["report"]["language"] == "en"


@pytest.mark.synthetic
async def test_stored_context_data_is_served_point_in_time(tmp_path: Path) -> None:
    macro = MacroStore(tmp_path / "macro" / "macro.sqlite3")
    macro.add(
        [
            Observation(
                series_id="CPIAUCSL",
                period=date(2026, 10, 1),
                value=D("320.1"),
                realtime_start=date(2026, 11, 10),
                realtime_end=date(9999, 12, 31),
            )
        ],
        T,
    )
    macro.close()
    news = NewsStore(tmp_path / "news" / "news.sqlite3")
    news.add(
        Item(
            item_id="i1",
            source_id="sec-press",
            url="https://www.sec.gov/a",
            title="SEC news",
            collected_at=T,
            available_at=T,
            content_hash="h",
            excerpt="short",
        )
    )
    news.close()
    chain = ChainStore(tmp_path / "onchain" / "chain.sqlite3")
    chain.observe(
        [
            ObservedBlock(
                header=BlockHeader(
                    height=100,
                    block_hash="a" * 64,
                    previous_hash=None,
                    header_time=T,
                    difficulty=2.0,
                ),
                observed_at=T,
                source="synthetic",
            )
        ]
    )
    chain.close()
    async with client(settings(data_dir=str(tmp_path))) as http:
        before = (
            await http.get("/api/v1/macro/cpi-all-items", params={"as_of": "2026-11-10T00:00:00Z"})
        ).json()
        after = (
            await http.get("/api/v1/macro/cpi-all-items", params={"as_of": "2026-11-12T00:00:00Z"})
        ).json()
        assert before["items"] == [] and after["items"][0]["value"] == "320.1"
        assert (await http.get("/api/v1/macro/nope")).status_code == 404
        items = (await http.get("/api/v1/news", params={"as_of": "2027-01-01T00:00:00Z"})).json()[
            "items"
        ]
        assert items[0]["attribution"] == "Source: SEC.gov" and items[0]["excerpt"] == "short"
        assert (await http.get("/api/v1/news", params={"as_of": "2026-01-01T00:00:00Z"})).json()[
            "items"
        ] == []
        blocks = (
            await http.get("/api/v1/onchain/blocks", params={"as_of": "2027-01-01T00:00:00Z"})
        ).json()
        assert blocks["items"][0]["height"] == 100
        metrics = (
            await http.get("/api/v1/onchain/metrics", params={"as_of": "2027-01-01T00:00:00Z"})
        ).json()
        assert metrics["tip_height"] == 100 and "estimate" in metrics["note"]
        assert (await http.get("/api/v1/strategies")).json()[0]["maturity"]
        assert (await http.get("/api/v1/risk/policy")).json()["simulation_only"] is True


# --- paper accounts and event stream ------------------------------------------


def paper_account(path: Path) -> int:
    engine, clock = make_engine(path)
    engine.seed(BTC, [bar(i) for i in range(0, 60)])
    for index in range(60, 100):
        item = bar(index)
        clock.now = item.available_at
        engine.ingest(BTC, item)
    count = engine.store.count()
    engine.close()
    return count


def sse(text: str) -> list[dict[str, str]]:
    frames = []
    for block in text.split("\n\n"):
        fields = dict(
            line.split(": ", 1) for line in block.splitlines() if not line.startswith(":")
        )
        if fields:
            frames.append(fields)
    return frames


@pytest.mark.synthetic
async def test_paper_accounts_are_read_and_streamed_without_loss(tmp_path: Path) -> None:
    count = paper_account(tmp_path / "acct.sqlite3")
    async with client(settings(paper_dir=str(tmp_path)), poll_seconds=0.01) as http:
        assert (await http.get("/api/v1/paper/accounts")).json() == ["acct"]
        status = (await http.get("/api/v1/paper/accounts/acct")).json()
        assert status["simulated"] is True and status["label"] == "exploratory"
        page = (await http.get("/api/v1/paper/accounts/acct/events", params={"limit": 3})).json()
        assert [e["seq"] for e in page["events"]] == [1, 2, 3] and page["tip"] == count
        for name in ("nope", "..%2Facct", "a b", "acct.sqlite3"):
            assert (await http.get(f"/api/v1/paper/accounts/{name}")).status_code in (404, 422), (
                name
            )
        full = sse((await http.get("/api/v1/events/paper/acct", params={"follow": False})).text)
        assert full[0]["event"] == "snapshot" and len(full) == count + 1
        ids = [int(f["id"]) for f in full[1:]]
        assert ids == list(range(1, count + 1))  # every journal entry, in order, once
        resumed = sse(
            (
                await http.get(
                    "/api/v1/events/paper/acct",
                    params={"follow": False},
                    headers={"Last-Event-ID": str(count - 2)},
                )
            ).text
        )
        assert [int(f["id"]) for f in resumed[1:]] == [count - 1, count]
        replaced = sse(
            (
                await http.get(
                    "/api/v1/events/paper/acct", params={"follow": False, "cursor": count + 50}
                )
            ).text
        )
        assert replaced[1]["event"] == "reset" and replaced[2]["id"] == "1"
        bad = await http.get("/api/v1/events/paper/acct", headers={"Last-Event-ID": "x1"})
        assert bad.status_code == 422
        metrics = (await http.get("/api/v1/metrics")).json()
        assert metrics["open_streams"] == 0 and metrics["latency_ms"]["samples"] > 0


@pytest.mark.synthetic
async def test_the_stream_count_is_bounded(tmp_path: Path) -> None:
    from quantcore.api.errors import ApiError
    from quantcore.api.metrics import Metrics
    from quantcore.api.sources import Sources
    from quantcore.api.stream import build_stream_router

    paper_account(tmp_path / "acct.sqlite3")
    metrics = Metrics()
    metrics.streams = 1
    router = build_stream_router(Sources(settings(paper_dir=str(tmp_path)).api), metrics, 1)
    endpoint = router.routes[0].endpoint  # type: ignore[attr-defined]
    with pytest.raises(ApiError) as raised:
        await endpoint(None, "acct", 0, True, None)
    assert raised.value.status == 429 and metrics.streams == 1


@pytest.mark.synthetic
def test_the_server_refuses_a_public_bind_and_a_missing_token(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.delenv("QUANTCORE_API_TOKEN", raising=False)
    for argv in (["--host", "0.0.0.0"], ["--host", "192.168.0.2"], []):
        with pytest.raises(SystemExit):
            serve(argv)
    secret = Settings.from_env({"QUANTCORE_API_TOKEN": TOKEN})
    assert secret.api.token is not None and TOKEN not in repr(secret)


@pytest.mark.synthetic
async def test_unauthenticated_calls_do_not_drain_the_limit_and_extremes_are_422(
    tmp_path: Path,
) -> None:
    async with client(settings(rate_per_second=0.001, burst=2)) as http:
        for _ in range(5):
            denied = await http.get("/api/v1/health", headers={"Authorization": "x"})
            assert denied.status_code == 401
        assert (await http.get("/api/v1/health")).status_code == 200
    paper_account(tmp_path / "acct.sqlite3")
    async with client(settings(paper_dir=str(tmp_path), data_dir=str(tmp_path))) as http:
        huge = "99999999999999999999"
        for path, params in (
            ("paper/accounts/acct/events", {"cursor": huge}),
            ("events/paper/acct", {"cursor": huge, "follow": False}),
            ("context/BTC", {"as_of": "0001-01-01T00:00:00+01:00"}),
            ("context/BTC", {"as_of": "9999-12-31T00:00:00Z"}),
        ):
            assert (await http.get(f"/api/v1/{path}", params=params)).status_code == 422, path


@pytest.mark.synthetic
async def test_a_stream_slot_is_released_even_if_the_client_never_reads(tmp_path: Path) -> None:
    from quantcore.api.metrics import Metrics
    from quantcore.api.sources import Sources
    from quantcore.api.stream import build_stream_router

    paper_account(tmp_path / "acct.sqlite3")
    metrics = Metrics()
    router = build_stream_router(Sources(settings(paper_dir=str(tmp_path)).api), metrics, 1)
    endpoint = router.routes[0].endpoint  # type: ignore[attr-defined]

    class Gone:
        async def is_disconnected(self) -> bool:
            return True

    response = await endpoint(Gone(), "acct", 0, False, None)
    assert metrics.streams == 0  # nothing is held until the response runs

    async def receive() -> dict[str, str]:
        return {"type": "http.disconnect"}

    async def send(_message: object) -> None:
        raise OSError("connection reset")

    with pytest.raises(BaseException):  # noqa: B017 - the transport failed, whatever it raises
        await response({"type": "http", "asgi": {"spec_version": "2.4"}}, receive, send)
    assert metrics.streams == 0


@pytest.mark.synthetic
def test_the_server_avoids_the_proactor_loop_that_a_reset_client_can_stop() -> None:
    import asyncio
    import sys

    from quantcore.api.server import LOOP_FACTORY, build_server

    if sys.platform == "win32":
        assert LOOP_FACTORY is asyncio.SelectorEventLoop
    server = build_server(create_app(settings()))
    assert server.config.proxy_headers is False and server.config.access_log is False
