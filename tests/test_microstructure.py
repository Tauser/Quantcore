"""Synthetic fixtures for the public microstructure contracts and collectors."""

import asyncio
import json
import logging
import sqlite3
from contextlib import asynccontextmanager, closing
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from time import monotonic

import httpx
import pytest
from pydantic import ValidationError

from quantcore.domain.microstructure import (
    AggregateTrade,
    BookDelta,
    BookSnapshot,
    BookState,
    MicroInstrument,
    MicroObservation,
    PriceLevel,
    Trade,
)
from quantcore.domain.ohlcv import OHLCVCandleV2, OHLCVCandleV3
from quantcore.market_data import micro_collect
from quantcore.market_data.binance import BinanceSpotClient
from quantcore.market_data.binance_micro import (
    BinanceMicroRest,
    MicroReceipt,
    observe,
    stream_observation,
)
from quantcore.market_data.clock import ClockMonitor, ClockOptions
from quantcore.market_data.micro_collect import FeedMetrics, MicroCollector, MicroOptions, StreamEnd
from quantcore.market_data.micro_sqlite import SQLiteMicroStore
from quantcore.market_data.order_book import BookInvalid, LocalBook
from quantcore.market_data.persistence import write_with_retry
from quantcore.settings import BinanceSettings

pytestmark = pytest.mark.synthetic

NOW = datetime(2026, 1, 1, 0, 1, tzinfo=UTC)
AGO = NOW - timedelta(seconds=10)
MS = int(AGO.timestamp() * 1000)
SPOT = MicroInstrument(market="spot", symbol="TESTUSD", base_asset="TEST", quote_asset="USD")
FUTURES = SPOT.model_copy(update={"market": "usd-m-futures"})
LOG = logging.getLogger(__name__)


def clock(healthy=True):
    value = ClockMonitor(ClockOptions(), lambda: NOW, lambda: 0)
    value.read()
    if healthy:
        value.observe(NOW, NOW, 0, 0)
    return value


def trade(identifier, *, instrument=SPOT, price="1.000000000000000000000003", healthy=True):
    return observe(
        instrument,
        Trade.model_validate(
            {
                "trade_id": identifier,
                "price": price,
                "quantity": "2",
                "buyer_is_maker": True,
            }
        ),
        clock(healthy),
        MicroReceipt(NOW, 0 if healthy else None),
        transport="rest",
        resource="/trades",
        event=AGO,
    )


def level(price, qty="1"):
    return PriceLevel.model_validate({"price": price, "quantity": qty})


def snapshot():
    return BookSnapshot(
        generation="session",
        update_id=10,
        depth_limit=10,
        bids=(level("9"), level("8")),
        asks=(level("10"), level("11")),
    )


def delta(first, last, *, previous=None, bids=(), asks=(), generation="session"):
    return BookDelta(
        generation=generation,
        first_update_id=first,
        last_update_id=last,
        previous_update_id=previous,
        bids=bids,
        asks=asks,
    )


def test_trade_roundtrip_market_identity_and_aggressor():
    row = stream_observation(
        json.dumps(
            {
                "e": "trade",
                "s": SPOT.symbol,
                "E": MS + 1,
                "T": MS,
                "t": 14,
                "p": "1.000000000000000000000003",
                "q": "2",
                "m": True,
            }
        ),
        SPOT,
        "trade",
        "session",
        MicroReceipt(NOW, 0),
        clock(),
    )
    assert isinstance(row.data, Trade)
    assert row.data.trade_id == 14 and row.data.aggressor_side == "sell"
    assert row.data.price == Decimal("1.000000000000000000000003")
    assert MicroObservation.model_validate_json(row.model_dump_json()) == row
    assert row.provenance.event_at == AGO
    agg = stream_observation(
        json.dumps(
            {
                "e": "aggTrade",
                "s": FUTURES.symbol,
                "E": MS + 1,
                "T": MS,
                "a": 14,
                "f": 20,
                "l": 24,
                "p": "1.3",
                "q": "2",
                "nq": "1",
                "m": False,
            }
        ),
        FUTURES,
        "aggTrade",
        "session",
        MicroReceipt(NOW, 0),
        clock(),
    )
    assert isinstance(agg.data, AggregateTrade)
    assert agg.data.aggressor_side == "buy" and agg.data.non_rpi_quantity == 1
    assert (agg.data.aggregate_trade_id, agg.data.first_trade_id, agg.data.last_trade_id) == (
        14,
        20,
        24,
    )


@pytest.mark.parametrize("invalid", [1.2, True, "Infinity", "NaN", "-1", "0"])
def test_rejects_inexact_or_invalid_financial_values(invalid):
    with pytest.raises(ValidationError):
        trade(1, price=invalid)


def test_spot_book_absolute_removal_overlap_and_gap():
    book = LocalBook("spot", snapshot())
    assert book.apply(delta(7, 10)) is None
    state = book.apply(delta(10, 12, bids=(level("9", "0"), level("7", "5"))))
    assert state and state.best and state.best.bid.price == 8 and state.best.spread == 2
    assert book.apply(delta(10, 12)) is None
    state = book.apply(delta(12, 13, bids=(level("8", "7.000000001"),)))
    assert state and state.best and state.best.bid.quantity == Decimal("7.000000001")
    with pytest.raises(BookInvalid, match="delta_gap"):
        book.apply(delta(15, 16))
    with pytest.raises(BookInvalid, match="discarded_generation"):
        book.apply(delta(14, 14))


def test_futures_book_bridge_equal_boundary_and_strict_predecessor():
    book = LocalBook("usd-m-futures", snapshot())
    assert book.apply(delta(8, 9, previous=7)) is None
    assert book.apply(delta(8, 10, previous=7)).update_id == 10
    assert book.apply(delta(13, 15, previous=10)).update_id == 15
    assert book.apply(delta(11, 14, previous=10)) is None
    with pytest.raises(BookInvalid, match="delta_gap"):
        book.apply(delta(16, 18, previous=14))
    with pytest.raises(BookInvalid, match="snapshot_bridge_gap"):
        LocalBook("usd-m-futures", snapshot()).apply(delta(11, 12, previous=10))


def test_cross_and_unknown_depth_never_publish_quote():
    book = LocalBook("spot", snapshot())
    with pytest.raises(BookInvalid, match="crossed_book"):
        book.apply(delta(10, 11, bids=(level("10"),)))
    with pytest.raises(BookInvalid, match="snapshot_range_exhausted"):
        LocalBook("spot", snapshot()).apply(
            delta(10, 11, bids=(level("9", "0"), level("8", "0"), level("7")))
        )


def test_trade_transaction_gap_recovery_restart_and_causality(tmp_path):
    path = tmp_path / "micro.sqlite"
    store = SQLiteMicroStore(path)
    store.initialize_micro()
    released = NOW + timedelta(seconds=1)
    result = store.write_micro([trade(10), trade(14), trade(10)], release=lambda: released)
    assert (result.inserted, result.duplicates, result.gaps) == (2, 1, 1)
    assert store.trade_progress(SPOT, "trade") == (14, (11, 13))
    assert store.read_micro("spot", SPOT.symbol, as_of=NOW) == ()
    assert len(store.read_micro("spot", SPOT.symbol, as_of=released)) == 2

    reopened = SQLiteMicroStore(path)
    result = reopened.write_micro(
        [trade(11), trade(13), trade(12), trade(10, instrument=FUTURES)],
        release=lambda: released,
    )
    assert (result.inserted, result.late) == (4, 3)
    assert reopened.trade_progress(SPOT, "trade") == (14, None)
    assert len(reopened.read_micro("usd-m-futures", SPOT.symbol, as_of=released)) == 1
    result = reopened.write_micro([trade(10, price="3")], release=lambda: released)
    assert (result.inserted, result.conflicts) == (0, 1)
    rows = reopened.read_micro("spot", SPOT.symbol, as_of=released, limit=2)
    assert len(rows) == 2 and all(row.data.trade_id != 10 for _, row in rows)
    assert len(reopened.read_micro("spot", SPOT.symbol, as_of=released, after=rows[-1][0])) == 2
    with closing(sqlite3.connect(path)) as db:
        assert db.execute("PRAGMA integrity_check").fetchone() == ("ok",)
        assert db.execute("PRAGMA user_version").fetchone() == (3,)


def test_trade_recollection_has_separate_raw_provenance(tmp_path):
    store = SQLiteMicroStore(tmp_path / "micro.sqlite")
    store.initialize_micro()
    broken = trade(10, healthy=False)
    good = trade(10)
    store.write_micro([broken, good], release=lambda: None)
    assert len(store.read_micro("spot", SPOT.symbol)) == 2
    assert not store.read_micro("spot", SPOT.symbol, as_of=NOW)
    store.write_micro([good], release=lambda: NOW)
    latest = store.read_micro("spot", SPOT.symbol, as_of=NOW)
    assert len(latest) == 1 and latest[0][1].provenance.committed_at == NOW


def test_book_current_fails_closed_without_qualification_or_when_disconnected(tmp_path):
    store = SQLiteMicroStore(tmp_path / "micro.sqlite")
    store.initialize_micro()
    synchronized = LocalBook("spot", snapshot()).apply(delta(10, 11))
    assert synchronized is not None

    def record(state, stamp):
        store.write_micro(
            [
                observe(
                    SPOT,
                    state,
                    clock(),
                    MicroReceipt(NOW, 0),
                    transport="local",
                    resource="book_state",
                )
            ],
            release=lambda: stamp,
        )

    record(synchronized, NOW)
    assert store.current_book("spot", SPOT.symbol, NOW, timedelta(seconds=10)) == synchronized
    stale = store.current_book(
        "spot", SPOT.symbol, NOW + timedelta(seconds=15), timedelta(seconds=10)
    )
    assert stale.state == "invalid" and stale.best is None
    record(BookState(generation="session", state="invalid", reason="delta_gap"), NOW)
    current = store.current_book("spot", SPOT.symbol, NOW, timedelta(seconds=10))
    assert current.state == "invalid" and current.best is None


def test_book_restarts_after_gap_and_replays_new_snapshot(tmp_path, monkeypatch):
    store = SQLiteMicroStore(tmp_path / "micro.sqlite")
    store.initialize_micro()
    rest_clock = clock()
    snapshots = []
    connections = 0

    class NoThrottle:
        async def acquire(self, *_):
            return

    monkeypatch.setitem(micro_collect._CONNECTIONS, "spot", NoThrottle())

    class FakeRest:
        futures = False
        clock = rest_clock

        async def depth(self, instrument, generation, limit):
            snap = snapshot().model_copy(update={"generation": generation})
            snapshots.append(snap)
            return observe(
                instrument,
                snap,
                rest_clock,
                MicroReceipt(NOW, 0),
                transport="rest",
                resource="/depth",
            )

    def frame(first, last):
        return json.dumps(
            {
                "e": "depthUpdate",
                "s": SPOT.symbol,
                "E": MS,
                "U": first,
                "u": last,
                "a": [],
                "b": [],
            }
        )

    class Socket:
        def __init__(self, ends):
            self.ends = iter(ends)

        async def recv(self):
            last = next(self.ends, None)
            if last is None:
                await asyncio.Future()
            await asyncio.sleep(0.35 if last == 15 else 0.05)
            return frame(last - 1, last)

    @asynccontextmanager
    async def connect():
        nonlocal connections
        connections += 1
        yield Socket([11, 15] if connections == 1 else [11, 12])

    async def run():
        metrics = FeedMetrics()
        collector = MicroCollector(
            FakeRest(),
            store,
            [SPOT],
            LOG,
            connector=lambda *_: connect,
        )
        stream = asyncio.create_task(collector._stream(SPOT, "depth@100ms", metrics))
        try:
            async with asyncio.timeout(4):
                while metrics.resynchronizations < 2:
                    await asyncio.sleep(0.02)
        finally:
            stream.cancel()
            await asyncio.gather(stream, return_exceptions=True)
        assert metrics.gaps == 1

    asyncio.run(run())
    assert len(snapshots) == 2 and snapshots[0].generation != snapshots[1].generation
    rows = store.read_micro("spot", SPOT.symbol, kind="book_state")
    states = [row.data for _, row in rows]
    assert any(row.state == "invalid" and row.best is None for row in states)
    assert states[-1].state == "disconnected"
    assert all(row.update_id != 15 for row in states)


def test_bounded_queue_triggers_detectable_backpressure(tmp_path):
    class Socket:
        async def recv(self):
            return "{}"

    class FakeRest:
        futures = False
        clock = ClockMonitor(ClockOptions(), lambda: NOW, monotonic)

    async def run():
        collector = MicroCollector(
            FakeRest(),
            SQLiteMicroStore(tmp_path / "micro.sqlite"),
            [SPOT],
            LOG,
            options=MicroOptions(queue_size=1, queue_timeout=0.01),
        )
        queue = asyncio.Queue(1)
        metrics = FeedMetrics()
        with pytest.raises(StreamEnd, match="queue_saturated"):
            await collector._read_socket(Socket(), queue, metrics)
        assert queue.qsize() == metrics.queue_peak == metrics.backpressure == 1

    asyncio.run(run())


def test_public_spot_paginated_recovery_uses_exchange_endpoint():
    def handler(request):
        assert request.url.host == "api.binance.com"
        assert request.url.path == "/api/v3/historicalTrades"
        assert request.url.params["fromId"] == "10"
        return httpx.Response(
            200,
            json=[
                {
                    "id": 10,
                    "price": "1",
                    "qty": "2",
                    "quoteQty": "2",
                    "time": MS,
                    "isBuyerMaker": False,
                }
            ],
        )

    async def run():
        async with BinanceSpotClient(
            BinanceSettings(), LOG, transport=httpx.MockTransport(handler)
        ) as client:
            rows = await BinanceMicroRest(client, clock()).trades(SPOT, "trade", start=10)
            assert rows[0].data.trade_id == 10

    asyncio.run(run())


def test_sqlite_busy_is_retried_without_retrying_permanent_errors(tmp_path):
    calls = 0
    store = SQLiteMicroStore(tmp_path / "retry.sqlite")
    store.initialize_micro()

    def operation():
        nonlocal calls
        calls += 1
        if calls == 1:
            error = sqlite3.OperationalError("synthetic busy")
            error.sqlite_errorcode = sqlite3.SQLITE_BUSY
            raise error
        return store.write_micro([trade(1)], release=lambda: NOW)

    assert asyncio.run(write_with_retry(operation)).inserted == 1
    assert calls == 2
    with pytest.raises(sqlite3.OperationalError):
        asyncio.run(write_with_retry(lambda: (_ for _ in ()).throw(sqlite3.OperationalError())))


def test_spot_evidence_audits_legacy_anomaly_and_applies_commit_cutoff(tmp_path):
    store = SQLiteMicroStore(tmp_path / "candles.sqlite")
    series = ("binance", "spot", "TEST/USD", "1m")
    data = {
        "key": dict(zip(("venue", "market", "symbol", "timeframe"), series, strict=True))
        | {"open_time": NOW - timedelta(minutes=1)},
        "end_time": NOW,
        "open": "1",
        "high": "1",
        "low": "1",
        "close": "1",
        "volume": "5",
        "is_final": True,
        "event_at": NOW,
        "available_at": NOW - timedelta(seconds=2),
        "provenance": {
            "source_symbol": SPOT.symbol,
            "resource": "test@kline_1m",
            "transport": "websocket",
            "collected_at": NOW - timedelta(seconds=3),
        },
    }
    legacy = OHLCVCandleV2.model_validate(data)
    store.write_observations([legacy])
    assert store.candle_evidence(series)[0] == (legacy, None, "inconsistent_order")
    assert not store.candle_evidence(series, as_of=NOW)
    effective = NOW + timedelta(seconds=2)
    fresh = OHLCVCandleV3.model_validate(
        data
        | {
            "available_at": NOW,
            "clock_qualified": True,
            "provenance": data["provenance"] | {"collected_at": NOW},
            "statistics": {
                "quote_volume": "5",
                "trade_count": 2,
                "taker_buy_base_volume": "2",
                "taker_buy_quote_volume": "2",
            },
        }
    )
    store.write_observations([fresh])
    assert store.archived_candle_evidence(series) == ((1, (legacy, None, "inconsistent_order")),)
    store.certify_candles([fresh], effective)
    assert not store.candle_evidence(series, as_of=NOW)
    assert store.candle_evidence(series, as_of=effective)[0] == (fresh, effective, "qualified")
