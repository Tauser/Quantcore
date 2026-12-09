"""Synthetic frames through the in-memory live feed into the paper engine (F7.1)."""

import asyncio
import json
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from datetime import UTC, datetime, timedelta
from decimal import Decimal as D
from pathlib import Path

import pytest
from paper_support import OPEN, Clock, Dip, config, spec

from quantcore.market_data.binance import EPOCH, MILLISECOND, SpotInterval, SpotSymbol
from quantcore.market_data.websocket import KlineStream
from quantcore.paper import live
from quantcore.paper.engine import PaperEngine
from quantcore.paper.store import PaperStore
from quantcore.quantitative.indicator_types import IndicatorBar
from quantcore.strategy.engine import StrategyConfig

pytestmark = [pytest.mark.synthetic, pytest.mark.anyio]
START = datetime(2026, 1, 1, tzinfo=UTC)
FIVE = timedelta(minutes=5)
SYMBOL = SpotSymbol.model_validate(
    {
        "symbol": "BTCUSDT",
        "baseAsset": "BTC",
        "quoteAsset": "USDT",
        "status": "TRADING",
        "isSpotTradingAllowed": True,
    }
)
STREAM = KlineStream(SYMBOL, SpotInterval.parse("5m"))
KEY = live.series_key(STREAM)


@pytest.fixture
def anyio_backend() -> str:
    return "asyncio"


def ms(value: datetime) -> int:
    return (value - EPOCH) // MILLISECOND


def frame(index: int, *, final: bool = True, close: str = "100.5") -> str:
    opening = START + FIVE * index
    event = opening + FIVE + timedelta(seconds=1) if final else opening + timedelta(minutes=1)
    return json.dumps(
        {
            "stream": STREAM.name,
            "data": {
                "e": "kline",
                "E": ms(event),
                "s": "BTCUSDT",
                "k": {
                    "t": ms(opening),
                    "T": ms(opening + FIVE) - 1,
                    "s": "BTCUSDT",
                    "i": "5m",
                    "f": 1,
                    "L": 2,
                    "n": 2,
                    "o": "100",
                    "c": close,
                    "l": "99.5",
                    "h": "101",
                    "v": "10",
                    "q": "1000",
                    "V": "5",
                    "Q": "500",
                    "x": final,
                },
            },
        }
    )


class FakeSocket:
    def __init__(self, frames: list[str], then: BaseException | None = None) -> None:
        self.sent: list[str] = []
        self._frames = [json.dumps({"result": None, "id": 1}), *frames]
        self._then = then

    async def send(self, message: str) -> None:
        self.sent.append(message)

    async def recv(self) -> str:
        if self._frames:
            return self._frames.pop(0)
        if self._then is not None:
            raise self._then
        await asyncio.sleep(3600)
        return ""


def connector(*sockets: FakeSocket) -> live.Connector:
    queue = list(sockets)

    @asynccontextmanager
    async def connect() -> AsyncIterator[FakeSocket]:
        if not queue:
            await asyncio.sleep(3600)
        yield queue.pop(0)

    return connect


async def collect(feed: live.LiveKlineFeed, count: int) -> list[live.FeedEvent]:
    stop = asyncio.Event()
    events: list[live.FeedEvent] = []
    async with asyncio.timeout(10):
        async for event in feed.stream(stop):
            events.append(event)
            if len(events) >= count:
                stop.set()
    return events


async def test_only_final_candles_are_delivered_with_the_receipt_as_availability() -> None:
    socket = FakeSocket([frame(0, final=False), frame(0), frame(1)])
    received = datetime(2026, 1, 1, 0, 6, tzinfo=UTC)
    feed = live.LiveKlineFeed([STREAM], connector=connector(socket), now=lambda: received)
    events = await collect(feed, 3)
    assert events[0] == live.Connection(True, "subscribed")
    bars = [e for e in events if isinstance(e, live.Candle)]
    assert [b.bar.open_at for b in bars] == [START, START + FIVE]
    assert bars[0].key == "binance|spot|BTC/USDT"
    assert bars[0].bar.available_at == received and bars[0].bar.close == D("100.5")
    assert json.loads(socket.sent[0]) == {"method": "SUBSCRIBE", "params": [STREAM.name], "id": 1}


async def test_a_dropped_connection_is_reported_and_the_missing_candles_are_backfilled() -> None:
    first = FakeSocket([frame(0)], then=OSError("reset"))
    second = FakeSocket([frame(4)])
    asked: list[tuple[datetime, datetime]] = []

    async def backfill(_stream: KlineStream, start: datetime, stop: datetime) -> list[IndicatorBar]:
        asked.append((start, stop))
        return [
            IndicatorBar(
                open_at=START + FIVE * i,
                end_at=START + FIVE * (i + 1),
                available_at=START + FIVE * 9,  # fetched long after the live candle
                open=D(100),
                high=D(101),
                low=D(99),
                close=D(100),
                base_volume=D(1),
                reference=f"rest-{i}",
            )
            for i in (1, 2, 3)
        ]

    feed = live.LiveKlineFeed(
        [STREAM],
        backfill=backfill,
        connector=connector(first, second),
        now=lambda: START + FIVE * 5,
        reconnect_delay=0.01,
    )
    events = await collect(feed, 8)
    states = [e.connected for e in events if isinstance(e, live.Connection)]
    assert states == [True, False, True]
    candles = [e for e in events if isinstance(e, live.Candle)]
    assert [c.bar.open_at for c in candles] == [START + FIVE * i for i in (0, 1, 2, 3, 4)]
    assert [c.backfill for c in candles] == [False, True, True, True, False]
    available = [c.bar.available_at for c in candles]
    assert available == sorted(available)  # a repaired candle never outruns the live one
    assert asked == [(START + FIVE, START + FIVE * 4)]
    assert feed.reconnects == 1


async def test_invalid_frames_are_counted_and_never_become_candles() -> None:
    socket = FakeSocket(["not json", json.dumps({"stream": "x", "data": {}}), frame(0)])
    feed = live.LiveKlineFeed([STREAM], connector=connector(socket), now=lambda: START + FIVE * 2)
    events = await collect(feed, 2)
    assert [e for e in events if isinstance(e, live.Candle)][0].bar.open_at == START
    assert feed.invalid_frames == 2


async def test_the_feed_drives_the_engine_and_a_disconnect_blocks_decisions(
    tmp_path: Path,
) -> None:
    cfg = config(
        spec("binance|spot|BTC/USDT"),
        guard=config().guard.model_copy(update={"max_decision_age": timedelta(minutes=4)}),
    )
    store = PaperStore(tmp_path / "live.sqlite3")
    OPEN.append(store)
    clock = Clock()
    engine = PaperEngine(
        cfg, store, [Dip(StrategyConfig(stop_atr=D("0.5"), target_atr=D("0.8")))], now=clock
    )
    history = [
        IndicatorBar(
            open_at=START - FIVE * (30 - i),
            end_at=START - FIVE * (29 - i),
            available_at=START - FIVE * (29 - i),
            open=D(100),
            high=D(101),
            low=D(99),
            close=D(100),
            base_volume=D(1000),
            reference=f"h-{i}",
        )
        for i in range(30)
    ]
    engine.seed(KEY, history)
    frames = [frame(0, close="99.8"), frame(1, close="99.6")]
    first = FakeSocket(frames, then=OSError("reset"))
    now = START + FIVE * 3
    clock.now = now
    feed = live.LiveKlineFeed(
        [STREAM], connector=connector(first), now=lambda: now, reconnect_delay=0.01
    )
    stop = asyncio.Event()
    seen: list[str] = []

    def watch(event: live.FeedEvent, status: str) -> None:
        seen.append(status)
        if isinstance(event, live.Connection) and not event.connected:
            stop.set()

    async with asyncio.timeout(10):
        stats = await live.run(engine, feed, stop, on_event=watch)
    assert (
        stats.applied == 2
        and len(stats.ingest_ms) == 2
        and seen == ["subscribed", "processed", "processed", "OSError"]
    )
    assert engine.guard.connected is False
    assert "disconnected:OSError" in engine.guard.reasons()
    assert engine.reconcile()["ok"] is True
    assert seen[:1] == ["subscribed"]
