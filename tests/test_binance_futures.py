"""Synthetic fixtures for Binance USD-M contract and transport boundaries."""

import asyncio
import json
import logging
import sqlite3
import sys
from contextlib import asynccontextmanager, closing
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from itertools import pairwise
from time import monotonic

import httpx
import pytest
from pydantic import ValidationError

from quantcore.domain.futures import (
    FundingRate,
    FuturesCandle,
    FuturesObservation,
    MarkPrice,
    PerpetualInstrument,
)
from quantcore.market_data.binance import EPOCH, MILLISECOND, BinanceDataError, RestRateLimiter
from quantcore.market_data.binance_futures import (
    CATALOG,
    FUNDING,
    KLINES,
    OPEN_INTEREST_HISTORY,
    PREMIUM_INDEX,
    TIME,
    BinanceFuturesClient,
)
from quantcore.market_data.clock import ClockMonitor, ClockOptions
from quantcore.market_data.futures import main as futures_main
from quantcore.market_data.futures_recovery import recover_final_candles
from quantcore.market_data.futures_sqlite import FuturesUTCVisibilityError, SQLiteFuturesStore
from quantcore.market_data.futures_stream import Delivery, FuturesCollector, normalize_frame
from quantcore.market_data.sqlite import SQLiteCandleStore
from quantcore.market_data.streaming import StreamOptions
from quantcore.settings import BinanceSettings

pytestmark = pytest.mark.synthetic
LOGGER = logging.getLogger(__name__)
BTC = PerpetualInstrument(
    symbol="BTCUSDT", base_asset="BTC", quote_asset="USDT", margin_asset="USDT"
)
START = datetime(2026, 1, 1, tzinfo=UTC)
MINUTE = timedelta(minutes=1)


def ms(stamp):
    return (stamp - EPOCH) // MILLISECOND


def bar(open_at):
    return [
        ms(open_at),
        "30",
        "31",
        "29",
        "30",
        "0.1234567890123456789012345678",
        ms(open_at + MINUTE) - 1,
        "4.0",
        1,
        "0",
        "0",
        "0",
    ]


def clock_at(now):
    result = ClockMonitor(ClockOptions(), lambda: now, lambda: 50.0)
    result.read()
    result.observe(now, now, 0, 50)
    return result


def mark_frame(stamp, *, rate="0.0001"):
    return json.dumps(
        {
            "stream": "btcusdt@markPrice@1s",
            "data": {
                "e": "markPriceUpdate",
                "E": ms(stamp),
                "s": "BTCUSDT",
                "p": "25",
                "i": "26",
                "r": rate,
                "T": ms(stamp + MINUTE),
            },
        }
    )


def frame_data(frame):
    event = json.loads(frame)
    return {event["stream"]: BTC}


def mark_observation(data=None, *, status="qualified"):
    return FuturesObservation(
        instrument=BTC,
        transport="rest",
        resource=PREMIUM_INDEX,
        event_at=START,
        published_at=None,
        collected_at=START + MILLISECOND,
        processed_at=START + MINUTE,
        temporal_status=status,
        available_at=START + MINUTE if status == "qualified" else None,
        data=data or MarkPrice.model_validate({"price": "20.0"}),
    )


@pytest.mark.parametrize("value", [2.0, False, float("inf"), "NaN", "Infinity", "0", "-2"])
def test_financial_values_reject_nonpositive_and_inexact_prices(value):
    with pytest.raises(ValidationError):
        MarkPrice.model_validate({"price": value})


def test_contracts_round_trip_and_reject_impossible_times():
    row = mark_observation(MarkPrice.model_validate({"price": "2.12345678901234567890123456789"}))
    assert FuturesObservation.model_validate_json(row.model_dump_json()) == row
    assert isinstance(row.model_dump(mode="json")["data"]["price"], str)
    values = row.model_dump()
    with pytest.raises(ValidationError):
        FuturesObservation.model_validate({**values, "event_at": row.processed_at})
    with pytest.raises(ValidationError):
        FuturesObservation.model_validate({**values, "temporal_status": "clock_unqualified"})
    with pytest.raises(ValidationError):
        FuturesObservation.model_validate({**values, "event_at": datetime(2026, 1, 1)})
    with pytest.raises(ValidationError):
        PerpetualInstrument.model_validate({**BTC.model_dump(), "market": "spot"})


def test_units_funding_and_missing_data_in_websocket():
    now = START + timedelta(seconds=5)
    clock = clock_at(now)
    frame = mark_frame(START)
    rows = normalize_frame(Delivery(frame, now, 0), frame_data(frame), "1m", clock)
    assert [row.data.kind for row in rows] == ["mark_price", "index_price", "funding"]
    assert rows[0].data.price == Decimal("25")
    assert rows[1].data.price == Decimal("26")
    funding = rows[2].data
    assert funding.state == "announced"
    assert funding.effective_at == START + MINUTE
    assert funding.charge_mark_price is None
    assert rows[2].available_at == now
    missing = mark_frame(START, rate="")
    assert len(normalize_frame(Delivery(missing, now, 0), frame_data(missing), "1m", clock)) == 2
    bad = mark_frame(START, rate=True)
    with pytest.raises(BinanceDataError):
        normalize_frame(Delivery(bad, now, 0), frame_data(bad), "1m", clock)


def test_temporal_checks_preserve_original_observations():
    frame = mark_frame(START + MINUTE)
    clock = clock_at(START)
    rows = normalize_frame(Delivery(frame, START, 0), frame_data(frame), "1m", clock)
    assert {row.temporal_status for row in rows} == {"inconsistent_order"}
    assert rows[0].event_at == START + MINUTE
    assert rows[0].published_at == START + MINUTE
    assert rows[0].collected_at == START
    assert rows[0].available_at is None
    frame = mark_frame(START)
    rows = normalize_frame(Delivery(frame, START, 3), frame_data(frame), "1m", clock)
    assert {row.temporal_status for row in rows} == {"clock_unqualified"}
    assert rows[0].available_at is None


def test_liquidation_uses_source_execution_and_dispatch_and_actual_fill(tmp_path):
    frame = json.dumps(
        {
            "stream": "btcusdt@forceOrder",
            "data": {
                "e": "forceOrder",
                "E": ms(START + MILLISECOND),
                "st": 1,
                "o": {
                    "s": "BTCUSDT",
                    "S": "SELL",
                    "o": "LIMIT",
                    "f": "IOC",
                    "X": "PARTIALLY_FILLED",
                    "q": "3",
                    "p": "20",
                    "ap": "21",
                    "l": "1",
                    "z": "2",
                    "T": ms(START),
                },
            },
        }
    )
    now = START + MINUTE
    rows = normalize_frame(Delivery(frame, now, 0), frame_data(frame), "1m", clock_at(now))
    assert rows[0].event_at == START
    assert rows[0].published_at == START + MILLISECOND
    assert rows[0].data.base_quantity == Decimal("3")
    assert rows[0].data.filled_base == Decimal("2")
    store = SQLiteFuturesStore(tmp_path / "data.sqlite")
    committed = now + MILLISECOND
    assert store.write_futures((*rows, *rows), release=lambda: committed) == 1
    assert store.research_as_of(BTC.symbol, now) == ()
    assert store.research_as_of(BTC.symbol, committed) == (
        rows[0].model_copy(update={"committed_at": committed}),
    )
    with pytest.raises(BinanceDataError):
        normalize_frame(
            Delivery(frame.replace('"st": 1', '"st": 2'), now, 0),
            frame_data(frame),
            "1m",
            clock_at(now),
        )


def test_v3_migration_is_additive_and_research_query_excludes_conflicts(tmp_path):
    db = tmp_path / "shared.sqlite"
    SQLiteCandleStore(db)
    store = SQLiteFuturesStore(db)
    row = mark_observation()
    committed = START + MINUTE + MILLISECOND
    assert store.write_futures([mark_observation(status="clock_unqualified")]) == 1
    assert store.research_as_of(BTC.symbol, START + MINUTE) == ()
    assert (
        store.write_futures(
            [row, mark_observation(MarkPrice.model_validate({"price": "20"}))],
            release=lambda: committed,
        )
        == 1
    )
    assert store.research_as_of(BTC.symbol, START) == ()
    assert store.research_as_of(BTC.symbol, START + MINUTE) == ()
    assert store.research_as_of(BTC.symbol, committed) == (
        row.model_copy(update={"committed_at": committed}),
    )
    conflict_at = START + 2 * MINUTE
    conflict = FuturesObservation.model_validate(
        {
            **row.model_dump(),
            "processed_at": conflict_at,
            "available_at": conflict_at,
            "data": {"kind": "mark_price", "price": "21"},
        }
    )

    def interrupted_release():
        raise RuntimeError("interrupted before recording release")

    with pytest.raises(RuntimeError, match="interrupted before recording release"):
        store.write_futures([conflict], release=interrupted_release)
    reopened = SQLiteFuturesStore(db)
    assert reopened.research_as_of(BTC.symbol, conflict_at) == (
        row.model_copy(update={"committed_at": committed}),
    )
    released_conflict_at = conflict_at + MILLISECOND
    assert reopened.write_futures([conflict], release=lambda: released_conflict_at) == 0
    assert store.research_as_of(BTC.symbol, committed) == (
        row.model_copy(update={"committed_at": committed}),
    )
    assert store.research_as_of(BTC.symbol, conflict_at) == (
        row.model_copy(update={"committed_at": committed}),
    )
    assert store.research_as_of(BTC.symbol, released_conflict_at) == ()
    variants = store.audit_series_as_of(BTC.symbol, "mark_price", released_conflict_at)
    assert len(variants) == 2
    assert {row.data.price for row in variants} == {Decimal("20"), Decimal("21")}
    assert len(store.audit_series_as_of(BTC.symbol, "mark_price", committed)) == 1

    assert reopened.write_futures([row]) == 0
    SQLiteCandleStore(db)
    with closing(sqlite3.connect(db)) as conn:
        assert conn.execute("PRAGMA user_version").fetchone() == (3,)
        assert conn.execute("PRAGMA integrity_check").fetchone() == ("ok",)
        assert conn.execute("SELECT count(*) FROM futures_liquidations_v1").fetchone() == (0,)


def test_confirmatory_reads_remain_blocked_even_with_a_stored_certificate(
    tmp_path, monkeypatch, capsys, caplog
):
    path = tmp_path / "source.sqlite"
    store = SQLiteFuturesStore(path)
    committed = START + MINUTE + MILLISECOND
    with pytest.raises(FuturesUTCVisibilityError):
        store.confirmable_as_of(BTC.symbol, committed)
    row = mark_observation()
    assert store.write_futures((row,), release=lambda: committed) == 1
    with pytest.raises(FuturesUTCVisibilityError):
        store.confirmable_as_of(BTC.symbol, committed)

    argv = [
        "futures",
        "read",
        "--db",
        str(path),
        "--symbol",
        BTC.symbol,
        "--as-of",
        committed.isoformat(),
    ]
    monkeypatch.setattr(sys, "argv", argv)
    assert futures_main() == 1
    assert capsys.readouterr().out == ""
    assert "historical UTC visibility has not been proven" in caplog.text
    monkeypatch.setattr(sys, "argv", [*argv, "--research-only"])
    assert futures_main() == 0
    assert FuturesObservation.model_validate_json(capsys.readouterr().out) == row.model_copy(
        update={"committed_at": committed}
    )


def test_futures_batch_rolls_back_on_input_failure(tmp_path):
    store = SQLiteFuturesStore(tmp_path / "rollback.sqlite")

    def failed_page():
        yield mark_observation()
        raise RuntimeError("fixture failed after first row")

    with pytest.raises(RuntimeError, match="fixture failed"):
        store.write_futures(failed_page())
    assert store.research_as_of(BTC.symbol, START + MINUTE) == ()


class RecordedLimiter(RestRateLimiter):
    def __init__(self):
        self.acquired = []
        self.deferred = []

    async def acquire(self, resource, spacing, max_wait):
        self.acquired.append((resource, spacing))

    def defer(self, seconds, *, status=None):
        self.deferred.append((seconds, status))


@pytest.mark.parametrize(("settled", "last_page"), [(False, 0), (True, 1)])
def test_rest_pagination_continues_after_empty_window_and_skips_open_candle(settled, last_page):
    bounds = []
    # A candle closed 10 s before the cutoff may still be incomplete on REST.
    cutoff = START + 1000 * MINUTE + timedelta(seconds=70 if settled else 10)

    def reply(request):
        path, query = request.url.path, request.url.params
        if path == TIME:
            return httpx.Response(200, json={"serverTime": ms(cutoff)})
        assert path == KLINES
        bounds.append((int(query["startTime"]), int(query["endTime"])))
        return httpx.Response(
            200,
            json={
                1: [bar(START)],
                2: [],
                3: [bar(START + 999 * MINUTE), bar(START + 1000 * MINUTE)],
            }[len(bounds)],
        )

    async def run():
        general, funding, stats = RecordedLimiter(), RecordedLimiter(), RecordedLimiter()
        async with BinanceFuturesClient(
            BinanceSettings(),
            LOGGER,
            transport=httpx.MockTransport(reply),
            limiters=(general, funding, stats),
        ) as client:
            pages = [
                page
                async for page in client.history(
                    KLINES, BTC, START, cutoff + MINUTE, clock_at(cutoff)
                )
            ]
        assert [len(page) for page in pages] == [1, 0, last_page]
        assert all(isinstance(row.data, FuturesCandle) for page in pages for row in page)
        assert pages[0][0].data.base_volume == Decimal("0.1234567890123456789012345678")
        assert pages[0][0].data.quote_volume == Decimal("4.0")
        assert pages[0][0].event_at == START + MINUTE
        assert all(left[1] + 1 == right[0] for left, right in pairwise(bounds))
        assert [weight for path, weight in general.acquired if path == KLINES] == [0.2] * 3
        assert not funding.acquired and not stats.acquired

    asyncio.run(run())


def test_funding_overlapping_timestamp_and_rate_limit_retry():
    records = [
        {
            "symbol": BTC.symbol,
            "fundingTime": ms(START + index * MINUTE),
            "fundingRate": "-0.001",
            "rateType": rate,
        }
        for index in range(200)
        for rate in (("Regular", "Special") if index == 199 else ("Regular",))
    ]
    attempts = 0

    def reply(request):
        nonlocal attempts
        if request.url.path == TIME:
            return httpx.Response(200, json={"serverTime": ms(START + 300 * MINUTE)})
        attempts += 1
        if attempts == 1:
            return httpx.Response(429, headers={"Retry-After": "1"})
        start = int(request.url.params["startTime"])
        return httpx.Response(
            200,
            json=[row for row in records if row["fundingTime"] >= start][:200],
        )

    async def run():
        general, funding, stats = RecordedLimiter(), RecordedLimiter(), RecordedLimiter()
        async with BinanceFuturesClient(
            BinanceSettings(),
            LOGGER,
            transport=httpx.MockTransport(reply),
            limiters=(general, funding, stats),
        ) as client:
            pages = [
                page
                async for page in client.history(
                    FUNDING, BTC, START, START + 300 * MINUTE, clock_at(START + 300 * MINUTE)
                )
            ]
        assert list(map(len, pages)) == [199, 2]
        assert {(row.data.state, row.data.rate_type) for row in pages[1]} == {
            ("applied", "Regular"),
            ("applied", "Special"),
        }
        assert all(isinstance(row.data, FundingRate) for page in pages for row in page)
        assert funding.acquired == [(FUNDING, 0.6)] * 3
        assert (1, 429) in general.deferred

    asyncio.run(run())


def test_statistics_retention_and_absent_notional():
    def reply(request):
        if request.url.path == TIME:
            return httpx.Response(200, json={"serverTime": ms(START + 2 * MINUTE)})
        assert request.url.path == OPEN_INTEREST_HISTORY
        return httpx.Response(
            200,
            json=[
                {
                    "symbol": BTC.symbol,
                    "timestamp": ms(START),
                    "sumOpenInterest": "23.5",
                }
            ],
        )

    async def run():
        general, funding, stats = RecordedLimiter(), RecordedLimiter(), RecordedLimiter()
        async with BinanceFuturesClient(
            BinanceSettings(),
            LOGGER,
            transport=httpx.MockTransport(reply),
            limiters=(general, funding, stats),
        ) as client:
            clock = clock_at(START + 2 * MINUTE)
            with pytest.raises(ValueError, match="last 30 days"):
                async for _ in client.history(
                    OPEN_INTEREST_HISTORY,
                    BTC,
                    START - timedelta(days=31),
                    START,
                    clock,
                ):
                    pytest.fail("out-of-retention page")
            async for rows in client.history(
                OPEN_INTEREST_HISTORY,
                BTC,
                START,
                START + MINUTE,
                clock,
            ):
                assert rows[0].data.base_quantity == Decimal("23.5")
                assert rows[0].data.quote_notional is None
                assert rows[0].published_at is None
        assert stats.acquired == [(OPEN_INTEREST_HISTORY, 0.3)]

    asyncio.run(run())


def test_catalog_accepts_unicode_assets_and_excludes_delivery_contracts():
    def reply(request):
        assert request.url.path == CATALOG
        return httpx.Response(
            200,
            json={
                "symbols": [
                    {
                        "contractType": "PERPETUAL",
                        "symbol": "样例USDT",
                        "baseAsset": "样例",
                        "quoteAsset": "USDT",
                        "marginAsset": "USDT",
                        "status": "TRADING",
                        "onboardDate": ms(START),
                    },
                    {"contractType": "CURRENT_QUARTER", "symbol": "BTCUSDT_260331"},
                ]
            },
        )

    async def run():
        async with BinanceFuturesClient(
            BinanceSettings(), LOGGER, transport=httpx.MockTransport(reply)
        ) as client:
            rows = await client.catalog(clock_at(datetime.now(UTC)))
        assert [row.instrument.symbol for row in rows] == ["样例USDT"]
        assert rows[0].event_at is None
        assert rows[0].data.onboard_at == START

    asyncio.run(run())


def test_stream_reconnects_drains_duplicates_and_preserves_late_data(tmp_path, monkeypatch):
    from quantcore.market_data import futures_stream

    monkeypatch.setattr(futures_stream, "_CONNECTION_LIMITER", RecordedLimiter())
    store = SQLiteFuturesStore(tmp_path / "stream.sqlite")
    stopped = None
    opens = 0
    later, earlier = datetime.now(UTC) - MINUTE, datetime.now(UTC) - 2 * MINUTE

    class Socket:
        def __init__(self, values):
            self.values = iter(values)

        async def recv(self):
            value = next(self.values, None)
            if value is not None:
                return value
            if opens == 1:
                raise OSError("fixture disconnect")
            await asyncio.sleep(0)
            stopped.set()
            await asyncio.Future()

    @asynccontextmanager
    async def connect():
        nonlocal opens
        opens += 1
        yield Socket(
            (mark_frame(later),)
            if opens == 1
            else (
                mark_frame(later),
                mark_frame(earlier),
            )
        )

    async def run():
        nonlocal stopped
        stopped = asyncio.Event()
        transport = httpx.MockTransport(
            lambda _: httpx.Response(
                200,
                json={"serverTime": ms(datetime.now(UTC))},
            )
        )
        async with BinanceFuturesClient(BinanceSettings(), LOGGER, transport=transport) as client:
            collector = FuturesCollector(
                client,
                store,
                (BTC,),
                "1m",
                LOGGER,
                connector=connect,
                options=StreamOptions(reconnect_initial=0.001, reconnect_max=0.01, queue_size=1),
                tick=monotonic,
            )
            async with asyncio.timeout(3):
                metrics = await collector.run(stopped)
        assert metrics.reconnects == 1
        assert metrics.duplicates == 3
        assert metrics.late == 2
        assert metrics.persisted == 6
        assert metrics.queue_peak <= 1
        assert len(store.research_as_of(BTC.symbol, datetime.now(UTC))) == 6

    asyncio.run(run())


def test_recovery_checkpoint_persists_gaps_and_fills_them_after_restart(tmp_path):
    path = tmp_path / "recover.sqlite"
    store = SQLiteFuturesStore(path)
    key = ("binance", "usd-m-futures", BTC.symbol, "1m")
    store.initialize_checkpoint(key, START)
    # The last candle (2 to 3 min) has settled for one minute at the cutoff.
    cutoff = START + 4 * MINUTE
    opens = [START, START + 2 * MINUTE]

    def handler(request):
        if request.url.path == TIME:
            return httpx.Response(200, json={"serverTime": ms(cutoff)})
        assert request.url.path == KLINES
        left = int(request.url.params["startTime"])
        right = int(request.url.params["endTime"])
        return httpx.Response(
            200, json=[bar(stamp) for stamp in opens if left <= ms(stamp) <= right]
        )

    async def run(target, end):
        async with BinanceFuturesClient(
            BinanceSettings(), LOGGER, transport=httpx.MockTransport(handler)
        ) as client:
            return await recover_final_candles(
                client,
                target,
                BTC,
                "1m",
                clock_at(end),
                until=end,
                writer=asyncio.Lock(),
            )

    assert asyncio.run(run(store, cutoff)) == (2, 2, 1)
    assert store.checkpoint(key) == START + 3 * MINUTE
    assert store.due_gap(key, cutoff)[:2] == (START + MINUTE, START + 2 * MINUTE)
    opens.insert(1, START + MINUTE)
    reopened = SQLiteFuturesStore(path)
    assert asyncio.run(run(reopened, cutoff + 6 * MINUTE)) == (1, 1, 1)
    assert reopened.latest_futures_final(BTC.symbol, "1m") == START + 2 * MINUTE
    next_gap = reopened.due_gap(key, cutoff + 6 * MINUTE)
    assert next_gap[:2] == (START + 3 * MINUTE, START + 9 * MINUTE)


def test_periodic_funding_polls_overlap_and_remain_idempotent(tmp_path):
    store = SQLiteFuturesStore(tmp_path / "poll.sqlite")
    requests = []
    settled = START + MINUTE

    def handler(request):
        if request.url.path == TIME:
            return httpx.Response(200, json={"serverTime": ms(settled)})
        assert request.url.path == FUNDING
        requests.append(request.url.params)
        return httpx.Response(
            200,
            json=[
                {
                    "symbol": BTC.symbol,
                    "fundingTime": ms(START),
                    "fundingRate": "0.00021",
                }
            ],
        )

    async def run():
        async with BinanceFuturesClient(
            BinanceSettings(), LOGGER, transport=httpx.MockTransport(handler)
        ) as client:
            collector = FuturesCollector(client, store, (BTC,), "1m", LOGGER)
            task = asyncio.create_task(collector._poll(BTC, FUNDING, 0))
            try:
                async with asyncio.timeout(5):
                    while collector.metrics.duplicates < 1:
                        await asyncio.sleep(0.01)
            finally:
                task.cancel()
                await asyncio.gather(task, return_exceptions=True)
            assert collector.metrics.rest_received >= 2
            assert collector.metrics.persisted == 1
            assert collector.metrics.series_state[f"{BTC.symbol}:{FUNDING}"] == "available"
            assert all(int(query["startTime"]) <= ms(START) for query in requests)

    asyncio.run(run())
