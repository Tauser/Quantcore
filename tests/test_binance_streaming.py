"""Deterministic Binance streaming tests with synthetic frames and REST responses."""

import asyncio
import json
import logging
import sqlite3
from collections.abc import AsyncIterator, Callable
from contextlib import asynccontextmanager, closing
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from pathlib import Path

import httpx
import pytest

from quantcore.domain.ohlcv import OHLCVCandle, OHLCVCandleV2, OHLCVCandleV3
from quantcore.market_data.binance import (
    EPOCH,
    MILLISECOND,
    BinanceDataError,
    BinanceRequestError,
    BinanceSpotClient,
    KlinePage,
    RestRateLimiter,
    ServerClockReading,
    SpotInterval,
    SpotSymbol,
)
from quantcore.market_data.clock import ClockOptions
from quantcore.market_data.sqlite import SQLiteCandleStore
from quantcore.market_data.streaming import BinanceKlineCollector, StreamOptions, _RestartConnection
from quantcore.market_data.websocket import KlineStream, decode_frame, normalize_message
from quantcore.settings import Settings

pytestmark = [pytest.mark.synthetic, pytest.mark.anyio]
START = datetime(2024, 1, 1, tzinfo=UTC)
LOGGER = logging.Logger("synthetic-stream-tests")
SYMBOL = SpotSymbol.model_validate(
    {
        "symbol": "TESTUSD",
        "baseAsset": "TEST",
        "quoteAsset": "USD",
        "status": "TRADING",
        "isSpotTradingAllowed": True,
    }
)
STREAM = KlineStream(SYMBOL, SpotInterval.parse("1m"))
STREAMS = {STREAM.name: STREAM}
PRICE = "1.000000000000000000000000000000001"


@pytest.fixture
def anyio_backend() -> str:
    return "asyncio"


def at(seconds: int) -> datetime:
    return START + timedelta(seconds=seconds)


def ms(value: datetime) -> int:
    return (value - EPOCH) // MILLISECOND


def frame(
    opening: int = 0,
    event: int = 10,
    *,
    final: bool = False,
    close: object = PRICE,
    **fields: object,
) -> dict[str, object]:
    return {
        "stream": STREAM.name,
        "data": {
            "e": "kline",
            "E": ms(at(event)),
            "s": SYMBOL.source_symbol,
            "k": {
                "t": ms(at(opening)),
                "T": ms(at(opening + 60)) - 1,
                "s": SYMBOL.source_symbol,
                "i": "1m",
                "f": 20,
                "L": 25,
                "n": 6,
                "o": PRICE,
                "c": close,
                "l": "0.9",
                "h": "2",
                "v": "1.25",
                "q": "1.26",
                "V": "0.5",
                "Q": "0.51",
                "x": final,
                **fields,
            },
        },
    }


def observation(
    opening: int = 0,
    event: int = 10,
    *,
    final: bool = False,
    close: str = PRICE,
    received: int = 400,
) -> OHLCVCandleV3:
    result = normalize_message(
        frame(opening, event, final=final, close=close), STREAMS, at(received)
    )
    assert result is not None
    return result.observation(at(received + 1))


def rest(opening: int, *, close: str = PRICE) -> OHLCVCandle:
    values = observation(opening, opening + 60, final=True, close=close).model_dump(
        exclude={"schema_version", "event_at", "available_at", "provenance", "clock_qualified"}
    )
    return OHLCVCandle.model_validate(
        values
        | {
            "provenance": {
                "transport": "rest",
                "resource": "/api/v3/klines",
                "source_symbol": SYMBOL.source_symbol,
                "collected_at": at(400),
            },
        }
    )


def test_normalization_preserves_exact_prices_finality_and_independent_clocks() -> None:
    partial = observation(event=61, received=55)
    final = observation(event=62, final=True, received=53)
    assert partial.is_final is False and final.is_final is True
    assert final.open == Decimal(PRICE)
    assert final.key.symbol == "TEST/USD"
    assert final.key.open_time == START and final.end_time == at(60)
    assert final.event_at == at(62)
    assert final.provenance.collected_at == at(53) and final.available_at == at(54)
    assert OHLCVCandleV3.model_validate_json(final.model_dump_json()) == final
    assert final.statistics and final.statistics.trade_count > 0


@pytest.mark.parametrize(
    "fields",
    [
        {"x": "false"},
        {"n": True},
        {"n": -1},
        {"s": "OTHERUSD"},
        {"i": "5m"},
        {"t": 0},
        {"T": 0},
        {"x": True},
        {"o": 1.2},
        {"c": "NaN"},
        {"c": "9"},
        {"q": "NaN"},
        {"V": "-1"},
        {"Q": "2"},
        {"f": 26},
    ],
)
def test_rejects_invalid_kline_fields(fields: dict[str, object]) -> None:
    with pytest.raises(BinanceDataError):
        normalize_message(frame(**fields), STREAMS, at(65))


def test_rejects_ambiguous_json_and_unsubscribed_stream() -> None:
    with pytest.raises(BinanceDataError):
        decode_frame('{"E":1,"E":2}')
    with pytest.raises(BinanceDataError):
        decode_frame('{"E":NaN}')
    with pytest.raises(BinanceDataError):
        normalize_message(frame() | {"stream": "otherusd@kline_1m"}, STREAMS, at(65))


def test_store_orders_ws_by_exchange_event_and_defends_finality(tmp_path: Path) -> None:
    path = tmp_path / "ws.sqlite3"
    store = SQLiteCandleStore(path)
    latest = observation(event=65, close="1.4")
    older_final = observation(event=61, final=True, close="1.6", received=500)
    duplicate = observation(event=65, close="1.4", received=501)
    same_clock_conflict = observation(event=65, close="1.3", received=503)
    assert [
        result.disposition
        for result in store.write_observations(
            [latest, older_final, duplicate, same_clock_conflict]
        )
    ] == ["inserted", "late", "duplicate", "conflict"]
    final = observation(event=66, final=True, close="1.5")
    store = SQLiteCandleStore(path)
    assert [
        result.disposition
        for result in store.write_observations(
            [final, observation(event=67), observation(event=68, final=True, close="1.7")]
        )
    ] == ["updated", "regression", "conflict"]
    assert store.read_series(*STREAM.series, limit=1) == (final,)
    with closing(sqlite3.connect(path)) as db:
        assert db.execute("SELECT count(*) FROM candle_conflicts").fetchone() == (2,)


def test_conflicting_final_rest_and_ws_are_audited_and_replay_is_idempotent(tmp_path: Path) -> None:
    path = tmp_path / "conflicts.sqlite3"
    store = SQLiteCandleStore(path)
    inferred = rest(0, close="1.2")
    store.write_page([inferred])
    final = observation(event=60, final=True, close="1.3")
    (result,) = store.write_observations([final])
    assert result.disposition == "updated" and result.conflict and not result.became_final
    assert store.write_page([inferred]).unchanged == 1
    inferred_later = rest(0, close="1.2")
    inferred_later = inferred_later.model_copy(
        update={
            "provenance": inferred_later.provenance.model_copy(update={"collected_at": at(500)})
        }
    )
    assert store.write_page([inferred_later]).unchanged == 1
    assert store.read_series(*STREAM.series) == (final,)
    with closing(sqlite3.connect(path)) as db:
        rows = db.execute("SELECT previous, incoming, disposition FROM candle_conflicts").fetchall()
    assert len(rows) == 2
    assert (inferred.model_dump_json(), final.model_dump_json(), "updated") in rows


def test_rest_recovery_keeps_ws_order_watermark(tmp_path: Path) -> None:
    store = SQLiteCandleStore(tmp_path / "watermark.sqlite3")
    partial = observation(event=65)
    store.write_observations([partial])
    candidate = rest(0)
    recovered = OHLCVCandleV2.model_validate(
        candidate.model_dump(exclude={"schema_version"})
        | {"available_at": at(401), "event_at": None}
    )
    store.write_observations([recovered])
    late = observation(event=63, final=True, close="1.1")
    assert store.write_observations([late])[0].disposition == "late"
    assert store.read_series(*STREAM.series) == (recovered,)


def test_migrates_v1_without_rewriting_rows_and_bounds_reads(tmp_path: Path) -> None:
    path = tmp_path / "legacy.sqlite3"
    first = rest(0)
    second = rest(60)
    with closing(sqlite3.connect(path)) as db, db:
        db.execute("""
            CREATE TABLE candles (
                venue TEXT NOT NULL, market TEXT NOT NULL, symbol TEXT NOT NULL,
                timeframe TEXT NOT NULL, open_time TEXT NOT NULL, observation TEXT NOT NULL,
                PRIMARY KEY (venue, market, symbol, timeframe, open_time)
            ) WITHOUT ROWID
            """)
        db.executemany(
            "INSERT INTO candles VALUES (?, ?, ?, ?, ?, ?)",
            (
                (
                    *STREAM.series,
                    row.key.open_time.isoformat(timespec="microseconds"),
                    row.model_dump_json(),
                )
                for row in (first, second)
            ),
        )
        db.execute("PRAGMA user_version = 1")
    store = SQLiteCandleStore(path)
    assert store.read_series(*STREAM.series) == (first, second)
    assert store.read_series(*STREAM.series, start=at(60), end=at(120), limit=2) == (second,)
    assert store.read_series(*STREAM.series, end=at(60), limit=1) == (first,)
    assert store.read_series(*STREAM.series, limit=1) == (first,)
    for limit in (0, -1, True, 2**63):
        with pytest.raises(ValueError):
            store.read_series(*STREAM.series, limit=limit)
    with pytest.raises(ValueError):
        store.read_series(*STREAM.series, start=at(1), end=at(1))
    with closing(sqlite3.connect(path)) as db:
        assert db.execute("PRAGMA user_version").fetchone() == (3,)
        assert db.execute("SELECT observation FROM candles ORDER BY open_time").fetchone() == (
            first.model_dump_json(),
        )


class SyntheticSocket:
    def __init__(self, *messages: object) -> None:
        self.messages: asyncio.Queue[object] = asyncio.Queue()
        for message in messages:
            self.messages.put_nowait(message)
        self.subscriptions: list[object] = []

    async def send(self, message: str) -> None:
        self.subscriptions.append(json.loads(message))

    async def recv(self) -> str:
        message = await self.messages.get()
        if isinstance(message, Exception):
            raise message
        return json.dumps(message)


class ImmediateAttempts(RestRateLimiter):
    async def acquire(self, resource: str, spacing: float, max_wait: float) -> None:
        assert resource == "websocket" and spacing >= 1.01 and max_wait > 0


class SyntheticRest(BinanceSpotClient):
    def __init__(self) -> None:
        self.time = at(150)
        self.candles = {0: rest(0)}
        self.requests: list[tuple[int, int, datetime]] = []
        self.first_request = asyncio.Event()
        self.resume = asyncio.Event()

    async def server_clock_reading(self) -> ServerClockReading:
        return ServerClockReading(self.time + timedelta(milliseconds=250), self.time, 0)

    async def kline_page(
        self,
        symbol: SpotSymbol,
        interval: SpotInterval,
        *,
        start_ms: int,
        stop_ms: int,
        limit: int,
        as_of: datetime,
    ) -> KlinePage:
        assert symbol == SYMBOL and interval == STREAM.interval and limit <= 1000
        self.requests.append((start_ms, stop_ms, as_of))
        self.first_request.set()
        await self.resume.wait()
        return KlinePage(
            tuple(
                candle.model_copy(
                    update={
                        "provenance": candle.provenance.model_copy(
                            update={"collected_at": self.time}
                        )
                    }
                )
                for offset, candle in sorted(self.candles.items())
                if start_ms <= ms(at(offset)) < stop_ms
            ),
            0,
        )


async def until(predicate: Callable[[], bool]) -> None:
    async with asyncio.timeout(5):
        while not predicate():
            await asyncio.sleep(0.01)


async def test_bootstrap_receives_before_rest_and_recovers_missing_ranges_on_reconnect(
    tmp_path: Path,
) -> None:
    store = SQLiteCandleStore(tmp_path / "recover.sqlite3")
    rest_source = SyntheticRest()
    ack = {"id": 1, "result": None}
    socket1 = SyntheticSocket(frame(120, 140), ack)
    socket2 = SyntheticSocket(ack, frame(180, 240, final=True), frame(120, 135))
    sockets = iter((socket1, socket2))
    closed: list[SyntheticSocket] = []

    @asynccontextmanager
    async def connect() -> AsyncIterator[SyntheticSocket]:
        socket = next(sockets)
        if socket is socket2:
            rest_source.candles[120] = rest(120)
            rest_source.candles[60] = rest(60)
            rest_source.time = at(250)
        try:
            yield socket
        finally:
            closed.append(socket)

    collector = BinanceKlineCollector(
        rest_source,
        store,
        [STREAM],
        LOGGER,
        StreamOptions(
            reconnect_initial=0.001,
            reconnect_max=0.001,
            supervision_interval=0.05,
            clock=ClockOptions(interval=0.05, jump_ms=110_000),
        ),
        connector=connect,
        connection_limiter=ImmediateAttempts(),
        now=lambda: rest_source.time,
    )
    stop = asyncio.Event()
    async with asyncio.TaskGroup() as group:
        group.create_task(collector.run(stop))
        try:
            await asyncio.wait_for(rest_source.first_request.wait(), 5)
            await until(lambda: collector.metrics.candles_processed >= 1)
            assert socket1.subscriptions == [
                {"method": "SUBSCRIBE", "params": [STREAM.name], "id": 1}
            ]
            assert store.read_series(*STREAM.series, start=at(120))[-1].is_final is False
            assert rest_source.requests[0] == (ms(at(0)), ms(at(120)), at(120))
            rest_source.resume.set()
            await until(lambda: collector.metrics.gaps == 1)
            assert store.checkpoint(STREAM.series) == at(120)
            assert store.due_gap(STREAM.series, at(151)) is not None
            socket1.messages.put_nowait(OSError("synthetic disconnect"))
            await until(
                lambda: (
                    collector.metrics.reconnects == 1
                    and store.checkpoint(STREAM.series) == at(180)
                    and store.due_gap(STREAM.series, at(251)) is None
                    and len(store.read_series(*STREAM.series)) == 4
                )
            )
        finally:
            stop.set()
    assert closed == [socket1, socket2]
    assert collector.metrics.connection_state == "stopped"
    assert collector.metrics.exchange_minus_local_ms == 250
    assert collector.metrics.out_of_order == collector.metrics.late == 1
    rows = SQLiteCandleStore(tmp_path / "recover.sqlite3").read_series(*STREAM.series)
    assert [candle.key.open_time for candle in rows] == [at(offset) for offset in (0, 60, 120, 180)]
    assert all(candle.is_final for candle in rows)
    assert rows[-1].provenance.transport == "websocket"
    assert rows[-2].provenance.transport == "rest"


async def test_full_application_queue_forces_reconnect_without_discarding_accepted_frame(
    tmp_path: Path,
) -> None:
    collector = BinanceKlineCollector(
        SyntheticRest(),
        SQLiteCandleStore(tmp_path / "bounded.sqlite3"),
        [STREAM],
        LOGGER,
        StreamOptions(queue_size=1, queue_timeout=0.01),
    )
    await collector._enqueue(frame(event=10), at(11))
    with pytest.raises(_RestartConnection, match="saturated"):
        await collector._enqueue(frame(event=15), at(16))
    queued = collector._queue.get_nowait()
    assert queued.event_at == at(10)
    assert collector.metrics.backpressure == 1


@pytest.mark.parametrize("disconnect", ["idle", "shutdown"])
async def test_subscribes_multiple_symbols_and_intervals_and_reconnects(
    tmp_path: Path,
    disconnect: str,
) -> None:
    second_symbol = SpotSymbol.model_validate(
        {
            "symbol": "OTHERUSD",
            "baseAsset": "OTHER",
            "quoteAsset": "USD",
            "status": "TRADING",
            "isSpotTradingAllowed": True,
        }
    )
    second_stream = KlineStream(second_symbol, SpotInterval.parse("1s"))
    ack = {"id": 1, "result": None}
    socket = SyntheticSocket(ack)
    if disconnect == "shutdown":
        socket.messages.put_nowait(
            {"stream": "!serverShutdown", "data": {"e": "serverShutdown", "E": ms(at(140))}}
        )
    resubscribed = asyncio.Event()
    ready = asyncio.Event()

    @asynccontextmanager
    async def connect() -> AsyncIterator[SyntheticSocket]:
        if not ready.is_set():
            ready.set()
            yield socket
        else:
            new_socket = SyntheticSocket(ack)
            resubscribed.set()
            yield new_socket

    collector = BinanceKlineCollector(
        SyntheticRest(),
        SQLiteCandleStore(tmp_path / "multi.sqlite3"),
        [STREAM, second_stream],
        LOGGER,
        StreamOptions(receive_timeout=0.1, reconnect_initial=0.001, reconnect_max=0.001),
        connector=connect,
        connection_limiter=ImmediateAttempts(),
        now=lambda: at(150),
    )
    stop = asyncio.Event()
    async with asyncio.TaskGroup() as group:
        group.create_task(collector.run(stop))
        try:
            await asyncio.wait_for(resubscribed.wait(), 5)
        finally:
            stop.set()
    assert socket.subscriptions == [
        {"method": "SUBSCRIBE", "params": [STREAM.name, second_stream.name], "id": 1}
    ]
    assert collector.metrics.reconnects >= 1


def test_legacy_rest_cannot_finalize_a_live_partial_without_settling(tmp_path: Path) -> None:
    store = SQLiteCandleStore(tmp_path / "unsettled.sqlite3")
    partial = observation(event=65)
    store.write_observations([partial])
    assert store.write_page([rest(0)]).unchanged == 1
    assert store.read_series(*STREAM.series) == (partial,)


def test_coverage_checkpoint_and_pending_gaps_survive_reopen(tmp_path: Path) -> None:
    path = tmp_path / "coverage.sqlite3"
    store = SQLiteCandleStore(path)
    store.initialize_checkpoint(STREAM.series, at(0))
    assert store.record_coverage(STREAM.series, at(0), at(120), [(at(0), at(60))], at(150))
    assert store.record_coverage(STREAM.series, at(120), at(180), [], at(250))
    reopened = SQLiteCandleStore(path)
    assert reopened.checkpoint(STREAM.series) == at(180)
    assert reopened.due_gap(STREAM.series, at(151)) == (at(0), at(60), at(150))
    assert reopened.record_coverage(
        STREAM.series, at(0), at(60), [], at(300), previous_check=at(150)
    )
    assert not reopened.record_coverage(
        STREAM.series, at(0), at(60), [(at(0), at(60))], at(300), previous_check=at(150)
    )
    assert reopened.due_gap(STREAM.series, at(350)) is None


async def test_stop_drains_buffered_frames_and_cancels_rest_wait(tmp_path: Path) -> None:
    store = SQLiteCandleStore(tmp_path / "shutdown.sqlite3")
    rest_source = SyntheticRest()
    socket = SyntheticSocket({"id": 1, "result": None}, *(frame(event=i) for i in range(1, 50)))
    closed = False

    @asynccontextmanager
    async def connect() -> AsyncIterator[SyntheticSocket]:
        nonlocal closed
        try:
            yield socket
        finally:
            closed = True

    collector = BinanceKlineCollector(
        rest_source,
        store,
        [STREAM],
        LOGGER,
        connector=connect,
        now=lambda: at(150),
    )
    stop = asyncio.Event()
    async with asyncio.TaskGroup() as group:
        group.create_task(collector.run(stop))
        try:
            await asyncio.wait_for(rest_source.first_request.wait(), 5)
            await until(socket.messages.empty)
        finally:
            stop.set()
    assert closed and collector.metrics.candles_processed == 49
    (row,) = store.read_series(*STREAM.series)
    assert isinstance(row, OHLCVCandleV3) and row.event_at == at(49)


async def test_retry_after_is_shared_by_rest_clients() -> None:
    limiter = RestRateLimiter()
    requests = 0

    def handler(_: httpx.Request) -> httpx.Response:
        nonlocal requests
        requests += 1
        return httpx.Response(429, headers={"Retry-After": "120"})

    settings = Settings().binance
    transport = httpx.MockTransport(handler)
    async with (
        BinanceSpotClient(settings, LOGGER, transport=transport, limiter=limiter) as first,
        BinanceSpotClient(settings, LOGGER, transport=transport, limiter=limiter) as second,
    ):
        for client in (first, second):
            with pytest.raises(BinanceRequestError, match="HTTP 429"):
                await client.server_time()
    assert requests == 1
