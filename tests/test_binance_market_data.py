"""Deterministic tests using synthetic Binance Spot HTTP response fixtures."""

import json
import logging
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from pathlib import Path

import httpx
import pytest

from quantcore.logging import create_logger
from quantcore.market_data import binance, ingestion
from quantcore.market_data.binance import BinanceDataError, BinanceRequestError, BinanceSpotClient
from quantcore.market_data.ingestion import CandleGap, collect_candles
from quantcore.market_data.sqlite import SQLiteCandleStore, StoreWrite
from quantcore.settings import BinanceSettings

pytestmark = [pytest.mark.anyio, pytest.mark.synthetic]

_START = datetime(2024, 1, 1, tzinfo=UTC)
_START_MS = 1_704_067_200_000
_MINUTE_MS = 60_000
_PRECISE = "1.000000000000000000000000000001"


@pytest.fixture
def anyio_backend() -> str:
    return "asyncio"


@pytest.fixture(autouse=True)
def clock(monkeypatch: pytest.MonkeyPatch) -> list[float]:
    current = [100.0]

    async def advance(delay: float) -> None:
        current[0] += delay

    monkeypatch.setattr(binance, "monotonic", lambda: current[0])
    monkeypatch.setattr(binance, "sleep", advance)
    return current


def _symbol(**changes: object) -> dict[str, object]:
    return {
        "symbol": "TESTUSD",
        "status": "TRADING",
        "baseAsset": "TEST",
        "quoteAsset": "USD",
        "isSpotTradingAllowed": True,
        **changes,
    }


def _row(minute: int) -> list[object]:
    opening = _START_MS + minute * _MINUTE_MS
    return [
        opening,
        _PRECISE,
        "2",
        "1",
        "1.5",
        "0.000000000000000000000000000009",
        opening + _MINUTE_MS - 1,
        "2.1",
        1,
        "0.000000000000000000000000000001",
        "0.2",
        "0",
    ]


def _client(
    handler: httpx.MockTransport, *, logger: logging.Logger | None = None, **kwargs: object
) -> BinanceSpotClient:
    settings = BinanceSettings.model_validate(kwargs)
    return BinanceSpotClient(settings, logger or logging.Logger("test"), transport=handler)


async def test_lists_tradable_spot_symbols_and_resolves_through_metadata() -> None:
    paths = []

    def respond(request: httpx.Request) -> httpx.Response:
        assert request.method == "GET"
        assert request.url.host == "data-api.binance.vision"
        assert "X-MBX-APIKEY" not in request.headers
        assert request.url.path == binance.EXCHANGE_INFO
        paths.append(request.url.params)
        if request.url.params.get("symbol") == "TESTUSD":
            return httpx.Response(200, json={"symbols": [_symbol()]})
        return httpx.Response(
            200,
            json={
                "symbols": [
                    _symbol(),
                    _symbol(symbol="HALTED", status="HALT"),
                    _symbol(symbol="MARGIN", isSpotTradingAllowed=False),
                    _symbol(symbol="資料USD", baseAsset="資料"),
                ]
            },
        )

    async with _client(httpx.MockTransport(respond)) as client:
        listed = await client.list_symbols()
        assert [item.canonical_symbol for item in listed] == ["TEST/USD", None]
        assert (await client.resolve_symbol(" test/usd ")).source_symbol == "TESTUSD"
        with pytest.raises(BinanceDataError, match="compatible"):
            await client.resolve_symbol("TES/TUSD")
    assert dict(paths[0]) == {"showPermissionSets": "false", "permissions": "SPOT"}
    assert dict(paths[1]) == {"showPermissionSets": "false", "symbol": "TESTUSD"}


@pytest.mark.parametrize(
    "symbols", [[_symbol(), _symbol()], [_symbol(baseAsset=" ")], [_symbol(isSpotTradingAllowed=1)]]
)
async def test_rejects_invalid_or_duplicate_symbol_metadata(symbols: object) -> None:
    transport = httpx.MockTransport(lambda _: httpx.Response(200, json={"symbols": symbols}))
    async with _client(transport) as client:
        with pytest.raises(BinanceDataError):
            await client.list_symbols()


async def test_retry_handles_disconnect_server_error_and_rate_limit(
    clock: list[float], capsys: pytest.CaptureFixture[str]
) -> None:
    times = []

    def respond(request: httpx.Request) -> httpx.Response:
        assert request.extensions["timeout"]["read"] == 7
        times.append(clock[0])
        match len(times):
            case 1:
                raise httpx.ReadError("synthetic private transport data", request=request)
            case 2:
                return httpx.Response(503, text="synthetic private response")
            case 3:
                return httpx.Response(429, headers={"Retry-After": "3"})
        return httpx.Response(200, json={"serverTime": _START_MS})

    async with _client(
        httpx.MockTransport(respond), logger=create_logger("INFO"), timeout_seconds=7
    ) as client:
        assert await client.server_time() == _START
    assert times == [100.0, 100.5, 101.5, 104.5]
    output = capsys.readouterr().err
    assert "synthetic private" not in output
    logs = [json.loads(line) for line in output.splitlines()]
    assert [log["fields"]["status"] for log in logs] == [None, 503, 429]
    assert {log["event"] for log in logs} == {"binance_request_retry"}


@pytest.mark.parametrize("status", [418, 429])
async def test_long_cooldown_blocks_follow_up_without_another_request(
    status: int, clock: list[float]
) -> None:
    attempts = 0

    def respond(_: httpx.Request) -> httpx.Response:
        nonlocal attempts
        attempts += 1
        if attempts == 1:
            return httpx.Response(status, headers={"Retry-After": "90"})
        return httpx.Response(200, json={"serverTime": _START_MS})

    async with _client(httpx.MockTransport(respond)) as client:
        for _ in range(2):
            with pytest.raises(BinanceRequestError) as failure:
                await client.server_time()
            assert failure.value.status == status
        assert attempts == 1
        clock[0] += 90
        assert await client.server_time() == _START
    assert attempts == 2


@pytest.mark.parametrize("status,expected_attempts", [(400, 1), (451, 1), (503, 3)])
async def test_permanent_failures_and_retry_exhaustion(status: int, expected_attempts: int) -> None:
    attempts = 0

    def respond(_: httpx.Request) -> httpx.Response:
        nonlocal attempts
        attempts += 1
        return httpx.Response(status, text="synthetic private response")

    async with _client(httpx.MockTransport(respond), max_retries=2) as client:
        with pytest.raises(BinanceRequestError) as failure:
            await client.server_time()
    assert failure.value.status == status
    assert "synthetic private" not in str(failure.value)
    assert attempts == expected_attempts


async def test_weighted_request_spacing(clock: list[float]) -> None:
    times = []

    def respond(request: httpx.Request) -> httpx.Response:
        times.append(clock[0])
        if request.url.path == binance.EXCHANGE_INFO:
            return httpx.Response(200, json={"symbols": [_symbol()]})
        return httpx.Response(200, json={"serverTime": _START_MS})

    async with _client(httpx.MockTransport(respond), weight_per_minute=120) as client:
        await client.list_symbols()
        await client.server_time()
        await client.server_time()
    assert times == [100.0, 110.0, 110.5]


@pytest.mark.parametrize(
    "response",
    [
        httpx.Response(200, text="synthetic malformed JSON"),
        httpx.Response(200, json={"serverTime": True}),
        httpx.Response(200, json={"serverTime": 10**20}),
    ],
)
async def test_rejects_invalid_server_time(response: httpx.Response) -> None:
    async with _client(httpx.MockTransport(lambda _: response)) as client:
        with pytest.raises(BinanceDataError):
            await client.server_time()


@pytest.mark.parametrize(
    "payload",
    [
        {"code": -1000},
        [[_START_MS, "1"]],
        [[*_row(0)[:1], 1.2, *_row(0)[2:]]],
        [[*_row(0)[:1], True, *_row(0)[2:]]],
        [[*_row(0)[:1], "NaN", *_row(0)[2:]]],
        [[*_row(0)[:2], "0.2", *_row(0)[3:]]],
        [[*_row(0)[:6], _START_MS + _MINUTE_MS, *_row(0)[7:]]],
        [[_START_MS + 1, *_row(0)[1:]]],
        [_row(1)],
        [_row(0), [*_row(0)[:4], "1.7", *_row(0)[5:]]],
    ],
)
async def test_rejects_malformed_out_of_range_or_conflicting_candles(payload: object) -> None:
    async with _client(httpx.MockTransport(lambda _: httpx.Response(200, json=payload))) as client:
        with pytest.raises(BinanceDataError):
            await client.kline_page(
                binance.SpotSymbol.model_validate(_symbol()),
                binance.SpotInterval.parse("1m"),
                start_ms=_START_MS,
                stop_ms=_START_MS + _MINUTE_MS,
                limit=2,
                as_of=_START + timedelta(minutes=1),
            )


async def test_paginated_backfill_tracks_empty_pages_gaps_partial_and_precision(
    tmp_path: Path,
) -> None:
    requested = []

    def respond(request: httpx.Request) -> httpx.Response:
        if request.url.path == binance.EXCHANGE_INFO:
            return httpx.Response(200, json={"symbols": [_symbol()]})
        if request.url.path == binance.SERVER_TIME:
            return httpx.Response(200, json={"serverTime": _START_MS + 8 * _MINUTE_MS + 30_000})
        assert request.url.path == binance.KLINES
        params = request.url.params
        assert params["interval"] == "1m"
        assert params["symbol"] == "TESTUSD"
        assert params["limit"] == "3"
        assert params["timeZone"] == "0"
        start_ms = int(params["startTime"]) - _START_MS
        stop_ms = int(params["endTime"]) + 1 - _START_MS
        requested.append((start_ms, stop_ms))
        rows = {0: [_row(2), _row(0), _row(0)], 3: [], 6: [_row(8), _row(6)]}
        return httpx.Response(200, json=rows[start_ms // _MINUTE_MS])

    store = SQLiteCandleStore(tmp_path / "test.sqlite3")
    async with _client(httpx.MockTransport(respond)) as client:
        result = await collect_candles(
            client, store, "TEST/USD", "60s", _START, _START + timedelta(minutes=9), page_size=3
        )
    assert requested == [(0, 180_000), (180_000, 360_000), (360_000, 510_001)]
    assert result.symbol == "TEST/USD"
    assert result.timeframe == "1m"
    assert result.pages == 3 and result.candles == 4
    assert result.partial_candles == result.duplicates_in_response == 1
    assert result.persistence == StoreWrite(inserted=4)
    assert result.gaps == (
        CandleGap(_START + timedelta(minutes=1), _START + timedelta(minutes=2), 1),
        CandleGap(_START + timedelta(minutes=3), _START + timedelta(minutes=6), 3),
        CandleGap(_START + timedelta(minutes=7), _START + timedelta(minutes=8), 1),
    )
    assert result.stale is True
    assert result.latest_final_end == _START + timedelta(minutes=7)
    candles = store.read_series("Binance", "Spot", "test/usd", "60s")
    assert [c.key.open_time.minute for c in candles] == [0, 2, 6, 8]
    assert [c.is_final for c in candles] == [True, True, True, False]
    assert str(candles[0].open) == _PRECISE
    assert candles[0].volume == Decimal("9e-30")
    assert candles[0].key.open_time.tzinfo is UTC
    assert candles[0].provenance.source_symbol == "TESTUSD"
    assert candles[0].provenance.resource == binance.KLINES
    assert candles[0].provenance.transport == "rest"


async def test_backfill_respects_bounds_including_submillisecond_offsets(tmp_path: Path) -> None:
    def respond(request: httpx.Request) -> httpx.Response:
        if request.url.path == binance.EXCHANGE_INFO:
            return httpx.Response(200, json={"symbols": [_symbol()]})
        if request.url.path == binance.SERVER_TIME:
            return httpx.Response(200, json={"serverTime": _START_MS + _MINUTE_MS * 3})
        assert int(request.url.params["startTime"]) == _START_MS + _MINUTE_MS
        assert int(request.url.params["endTime"]) == _START_MS + _MINUTE_MS * 2
        return httpx.Response(200, json=[_row(2)])

    store = SQLiteCandleStore(tmp_path / "test.sqlite3")
    async with _client(httpx.MockTransport(respond)) as client:
        start = _START + timedelta(microseconds=1)
        end = _START + timedelta(minutes=2, microseconds=1)
        first = await collect_candles(client, store, "TESTUSD", "1m", start, end)
        replay = await collect_candles(client, store, "TEST/USD", "1m", start, end)
    assert len(first.gaps) == 1 and first.gaps[0].missing_candles == 1
    assert first.stale is False
    assert first.persistence == StoreWrite(inserted=1)
    assert replay.persistence == StoreWrite(unchanged=1)


async def test_absence_of_closed_windows_does_not_mean_data_is_stale(tmp_path: Path) -> None:
    def respond(request: httpx.Request) -> httpx.Response:
        if request.url.path == binance.EXCHANGE_INFO:
            return httpx.Response(200, json={"symbols": [_symbol()]})
        assert request.url.path == binance.SERVER_TIME
        return httpx.Response(200, json={"serverTime": _START_MS - 1})

    store = SQLiteCandleStore(tmp_path / "test.sqlite3")
    async with _client(httpx.MockTransport(respond)) as client:
        report = await collect_candles(
            client, store, "TESTUSD", "1m", _START, _START + timedelta(minutes=1)
        )
    assert report.stale is None
    assert report.latest_final_end is None
    assert report.pages == 0 and not report.gaps


async def test_exchange_time_ahead_of_local_time_cannot_finalize_a_candle(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    local_time = _START + timedelta(seconds=59)

    class LocalClock(datetime):
        @classmethod
        def now(cls, tz: object = None) -> datetime:
            assert tz == UTC
            return local_time

    monkeypatch.setattr(ingestion, "datetime", LocalClock)

    def respond(request: httpx.Request) -> httpx.Response:
        if request.url.path == binance.EXCHANGE_INFO:
            return httpx.Response(200, json={"symbols": [_symbol()]})
        if request.url.path == binance.SERVER_TIME:
            return httpx.Response(200, json={"serverTime": _START_MS + _MINUTE_MS + 1})
        assert int(request.url.params["endTime"]) == _START_MS + 59_000
        return httpx.Response(200, json=[_row(0)])

    store = SQLiteCandleStore(tmp_path / "test.sqlite3")
    async with _client(httpx.MockTransport(respond)) as client:
        report = await collect_candles(
            client, store, "TESTUSD", "1m", _START, _START + timedelta(minutes=2)
        )
    assert report.as_of == local_time < report.exchange_time
    assert report.partial_candles == 1
    assert report.stale is None
    assert not store.read_series("binance", "spot", "TEST/USD", "1m")[0].is_final


async def test_interrupted_collection_retains_committed_pages_and_can_be_replayed(
    tmp_path: Path,
) -> None:
    fail = True

    def respond(request: httpx.Request) -> httpx.Response:
        if request.url.path == binance.EXCHANGE_INFO:
            return httpx.Response(200, json={"symbols": [_symbol()]})
        if request.url.path == binance.SERVER_TIME:
            return httpx.Response(200, json={"serverTime": _START_MS + _MINUTE_MS * 2})
        minute = (int(request.url.params["startTime"]) - _START_MS) // _MINUTE_MS
        if fail and minute == 1:
            return httpx.Response(503)
        return httpx.Response(200, json=[_row(minute)])

    store = SQLiteCandleStore(tmp_path / "test.sqlite3")
    end = _START + timedelta(minutes=2)
    async with _client(httpx.MockTransport(respond), max_retries=0) as client:
        with pytest.raises(BinanceRequestError):
            await collect_candles(client, store, "TESTUSD", "1m", _START, end, page_size=1)
        assert len(store.read_series("binance", "spot", "TEST/USD", "1m")) == 1
        fail = False
        report = await collect_candles(client, store, "TESTUSD", "1m", _START, end, page_size=1)
    assert report.persistence == StoreWrite(inserted=1, unchanged=1)


@pytest.mark.parametrize("interval", ["1M", "7m", "0s"])
async def test_rejects_unsupported_or_calendar_intervals(interval: str) -> None:
    with pytest.raises(ValueError):
        binance.SpotInterval.parse(interval)


@pytest.mark.parametrize("interval", ["3d", "1w"])
async def test_multiday_and_weekly_align_to_verified_utc_grid(interval: str) -> None:
    parsed = binance.SpotInterval.parse(interval)
    assert parsed.floor(_START_MS) == _START_MS
    assert parsed.ceil(_START_MS + 1) == _START_MS + parsed.duration_ms
