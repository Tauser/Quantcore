"""Synthetic labeled cases for the F3.4 anomaly and cross-venue evidence."""

import asyncio
import json
from datetime import UTC, datetime, timedelta
from decimal import Decimal as D
from random import Random

import httpx
import pytest
from test_intelligence_flow import START as FLOW_START
from test_intelligence_flow import book, sampled, tape, window

from quantcore.intelligence.anomaly_candles import (
    FairValueGapConfig,
    SpikeConfig,
    StopHuntConfig,
    classify_fair_value_gap,
    classify_spike,
    classify_stop_hunt,
)
from quantcore.intelligence.anomaly_controls import (
    deduplicate,
    detection_report,
    event_rates,
    session_of,
)
from quantcore.intelligence.anomaly_flow import (
    AddCancelConfig,
    MirrorConfig,
    TransientConfig,
    classify_add_cancel,
    classify_mirror,
    classify_transient,
    tape_window,
)
from quantcore.intelligence.cross_venue import (
    CrossVenueConfig,
    VolumeShareConfig,
    classify_cross_venue,
    classify_volume_share,
)
from quantcore.intelligence.segment import Segment, visible_segment
from quantcore.market_data.okx import (
    CANDLES,
    HISTORY_CANDLES,
    OkxError,
    OkxSettings,
    OkxSpotClient,
    OkxSpotInstrument,
    collect,
    parse_candles,
)
from quantcore.market_data.sqlite import SQLiteCandleStore
from quantcore.quantitative.contracts import SeriesId
from quantcore.quantitative.indicator_types import IndicatorBar
from quantcore.quantitative.orderflow_trades import select_trades

pytestmark = pytest.mark.synthetic

START = datetime(2026, 1, 1, tzinfo=UTC)
STEP = timedelta(minutes=1)
SPIKE_STATES = frozenset(
    {
        "price_spike_up",
        "price_spike_down",
        "volume_spike",
        "price_volume_spike_up",
        "price_volume_spike_down",
    }
)


def series(venue: str = "binance", symbol: str = "BTC/USDT") -> SeriesId:
    return SeriesId(
        venue=venue,
        market="spot",
        instrument=symbol,
        source="sqlite-candles",
        dataset="final-ohlcv-1m",
        version="1",
        unit=symbol.split("/")[1],
    )


def noise(index: int) -> D:
    """Deterministic, dispersed wiggle in [-0.02, 0.02] (a fixed LCG draw)."""

    return D(Random(index).randint(-20, 20)) / 1000


def candle(
    index: int,
    close: D,
    *,
    open_: D | None = None,
    high: D | None = None,
    low: D | None = None,
    volume: D | None = None,
    venue: str = "binance",
) -> IndicatorBar:
    open_ = open_ if open_ is not None else close
    return IndicatorBar(
        open_at=START + index * STEP,
        end_at=START + (index + 1) * STEP,
        available_at=START + (index + 1) * STEP + timedelta(seconds=1),
        open=open_,
        high=high if high is not None else max(open_, close) + D("0.01"),
        low=low if low is not None else min(open_, close) - D("0.01"),
        close=close,
        base_volume=volume if volume is not None else D(10) + 10 * noise(index),
        reference=f"{venue}:{index}",
    )


def segment(bars: list[IndicatorBar], venue: str = "binance", symbol: str = "BTC/USDT") -> Segment:
    return visible_segment(
        bars,
        series(venue, symbol),
        STEP,
        bars[-1].end_at + timedelta(seconds=2),
        required=1,
        stale_after=2,
    )


def calm(count: int, *, venue: str = "binance", level: D = D(100)) -> list[IndicatorBar]:
    return [candle(i, level + noise(i), venue=venue) for i in range(count)]


# Spikes ---------------------------------------------------------------------------


def test_spike_states_baseline_and_alternatives() -> None:
    base = calm(70)
    assert classify_spike(segment(base)).state == "none"
    up = base[:-1] + [candle(69, D(101), volume=D(50))]
    evidence = classify_spike(segment(up))
    assert evidence.state == "price_volume_spike_up"
    assert evidence.measurement("baseline_bars") == 60
    assert evidence.measurement("hour_utc") == 1
    assert "alternative: news or a scheduled event" in evidence.contradictions
    down = base[:-1] + [candle(69, D(99))]
    assert classify_spike(segment(down)).state == "price_spike_down"
    volume = base[:-1] + [candle(69, base[-2].close, volume=D(80))]
    assert classify_spike(segment(volume)).state == "volume_spike"
    assert classify_spike(segment(base[:30])).quality == "warm_up"
    flat = [candle(i, D(100), volume=D(1)) for i in range(70)]
    assert classify_spike(segment(flat)).quality == "domain"


def test_spike_detection_report_on_labeled_cases() -> None:
    cases = []
    for shift in range(10):
        base = [candle(i, D(100) + noise(i + shift)) for i in range(70)]
        planted = shift % 2 == 0
        last = D(102) if planted else base[-2].close + noise(shift) / 4
        bars = base[:-1] + [candle(69, last)]
        cases.append((classify_spike(segment(bars), SpikeConfig()), planted))
    cases.append((classify_spike(segment(calm(10))), True))
    report = detection_report(cases, positive=SPIKE_STATES)
    assert (report.true_positive, report.false_negative, report.abstained) == (5, 0, 1)
    assert report.false_positive == 0 and report.false_positive_rate == 0
    assert report.precision == 1 and report.recall == 1


# Stop hunts and fair value gaps ---------------------------------------------------


def _pool_path(
    final: list[tuple[D, D, D]], touches: tuple[str, str] = ("101", "101"), old_high: bool = False
) -> list[IndicatorBar]:
    """Two confirmed highs near 101 and a range below, then the given bars."""

    bars = [candle(i, D(100) + noise(i)) for i in range(40)]
    for index, touch in zip((10, 25), touches, strict=True):
        bars[index] = candle(index, D(100), high=D(touch))
    if old_high:  # an older, higher extreme before the pool formed
        bars[5] = candle(5, D(100), high=D(105))
    for offset, (high, low, close) in enumerate(final):
        index = 40 + offset
        bars.append(candle(index, close, open_=max(low, D(100)), high=high, low=low))
    return bars


def test_stop_hunt_candidate_versus_broken_pool() -> None:
    config = StopHuntConfig(lookback=43, confirm_bars=2)
    hunt = _pool_path([(D("101.2"), D(100), D("100.1")), (D("100.3"), D(100), D(100))])
    hunt.append(candle(42, D(100), low=D(100)))
    evidence = classify_stop_hunt(segment(hunt), config)
    assert evidence.state == "stop_hunt_up_candidate" and evidence.nature == "hypothesis"
    assert evidence.measurement("pool_level") == 101
    broken = _pool_path([(D("101.5"), D(100), D("101.4")), (D("101.8"), D("101.3"), D("101.7"))])
    broken.append(candle(42, D("101.6"), open_=D("101.6")))
    assert classify_stop_hunt(segment(broken), config).state == "pool_broken_up"
    # Pools below an older extreme and touches spread inside the tolerance still count.
    probe = [(D("101.2"), D(100), D("100.1")), (D("100.3"), D(100), D(100))]
    for path in (_pool_path(probe, old_high=True), _pool_path(probe, ("101", "101.05"))):
        path.append(candle(42, D(100), low=D(100)))
        assert classify_stop_hunt(segment(path), config).state == "stop_hunt_up_candidate"
    quiet = _pool_path([(D(100), D(100), D(100))] * 3)
    assert classify_stop_hunt(segment(quiet), config).state == "no_probe"
    no_pool = [candle(i, D(100) + D(i) / 10) for i in range(43)]
    assert classify_stop_hunt(segment(no_pool), config).state == "no_pool"


def test_fair_value_gap_open_mitigated_and_filled() -> None:
    config = FairValueGapConfig(lookback=10)
    bars = calm(7)
    bars += [
        candle(7, D(101), open_=D(100), high=D("101.5"), low=D("99.99")),
        candle(8, D(102), open_=D("101.5"), high=D("102.1"), low=D("101.4")),
        candle(9, D("102.2"), open_=D(102), high=D("102.3"), low=D("101.45")),
    ]
    evidence = classify_fair_value_gap(segment(bars), config)
    assert evidence.state == "bullish_fvg_open" and evidence.nature == "hypothesis"
    assert evidence.measurement("gap_low") == bars[6].high
    assert evidence.measurement("gap_high") == D("101.4")
    touched = bars[:-1] + [candle(9, D(101), open_=D(102), high=D("102.1"), low=D("100.5"))]
    assert classify_fair_value_gap(segment(touched), config).state == "bullish_fvg_mitigated"
    filled = bars[:-1] + [candle(9, D(100), open_=D(102), high=D("102.1"), low=D("99.9"))]
    assert classify_fair_value_gap(segment(filled), config).state == "none"


# Transient imbalance, add/cancel and mirror trades -------------------------------


def _flow_tape(shock: str, after: str) -> list:
    buckets = []
    for index in range(34):
        side = "buy" if index % 2 else "sell"
        fills = [("100", "1", "buy"), ("100", "1", "sell"), ("100", f"0.{1 + index % 3}", side)]
        if index == 30:
            fills = [("100", "5", shock)] * 3
        elif index > 30 and after != "mixed":
            fills = [("100", "2", after), ("100", "1", "sell" if after == "buy" else "buy")]
        buckets.append(fills)
    return tape(buckets)


def test_transient_versus_persistent_imbalance() -> None:
    config = TransientConfig(baseline=30, after_buckets=3)
    transient = classify_transient(window(_flow_tape("buy", "mixed"), 34), config)
    assert transient.state == "transient_buy_imbalance"
    assert transient.measurement("shock_delta_share") == 1
    persistent = classify_transient(window(_flow_tape("sell", "sell"), 34), config)
    assert persistent.state == "persistent_sell_imbalance"
    assert classify_transient(window(_flow_tape("buy", "mixed"), 20), config).quality == "warm_up"


def _depths(bid: list[str]) -> list:
    return [book(i + 1, i + 0.5, bid=d) for i, d in enumerate(bid)]


def test_add_cancel_candidate_needs_little_execution() -> None:
    config = AddCancelConfig(baseline=5, max_life=3)
    bids = ["5"] * 6 + ["30", "30", "5"] + ["5"] * 3
    seconds = len(bids)
    quiet = tape([[("100", "1", "buy"), ("100", "1", "sell")] for _ in range(seconds)])
    books = sampled(_depths(bids), seconds, band_bps=D(200))
    cutoff = FLOW_START + timedelta(seconds=seconds)
    evidence = classify_add_cancel(books, window(quiet, seconds, as_of=cutoff), config)
    assert evidence.state == "bid_add_cancel_candidate" and evidence.nature == "hypothesis"
    assert evidence.measurement("candidate_episodes") == 1
    assert "aggregated public feeds cannot prove intent or identify participants" in (
        evidence.contradictions
    )
    hit = [[("100", "1", "buy"), ("100", "1", "sell")] for _ in range(seconds)]
    for index in (6, 7):
        hit[index] = [("100", "30", "sell")]
    executed = classify_add_cancel(books, window(tape(hit), seconds, as_of=cutoff), config)
    assert executed.state == "none" and executed.measurement("removed_additions") == 1
    flat = sampled(_depths(["5"] * seconds), seconds, band_bps=D(200))
    assert classify_add_cancel(flat, window(quiet, seconds, as_of=cutoff), config).state == "none"


def _tape_window(rows: list, seconds: int):
    selection = select_trades(
        rows,
        instrument=rows[0].instrument,
        feed="trade",
        start=FLOW_START,
        end=FLOW_START + timedelta(seconds=seconds),
        as_of=FLOW_START + timedelta(seconds=seconds + 0.5),
    )
    return tape_window(selection, step=timedelta(seconds=1))


def test_mirror_trade_candidate_and_control_pairs() -> None:
    config = MirrorConfig(min_records=20, min_pairs=3)
    mirrored = [[("100", "0.7", "buy"), ("100", "0.7", "sell"), ("100.1", "1", "buy")]] * 10
    evidence = classify_mirror(_tape_window(tape(mirrored), 10), config)
    assert evidence.state == "mirror_pattern_candidate" and evidence.nature == "hypothesis"
    assert evidence.measurement("mirror_pairs") == 10
    same_side = [[("100", "0.7", "buy"), ("100", "0.7", "buy"), ("100.1", "1", "sell")]] * 10
    control = classify_mirror(_tape_window(tape(same_side), 10), config)
    assert control.state == "none" and control.measurement("same_side_control_pairs") == 10
    assert classify_mirror(_tape_window(tape(mirrored[:3]), 3), config).quality == "insufficient"


# Cross-venue ----------------------------------------------------------------------


def _venues(premium: list[D]) -> tuple[Segment, Segment]:
    first = calm(len(premium))
    second = [
        candle(i, bar.close * (1 + extra / 10_000) + noise(i + 2) / 10, venue="okx")
        for i, (bar, extra) in enumerate(zip(first, premium, strict=True))
    ]
    return segment(first), segment(second, "okx")


def test_cross_venue_aligned_anomaly_and_transient() -> None:
    config = CrossVenueConfig(baseline=60, confirm_bars=3)
    aligned = classify_cross_venue(*_venues([D(1)] * 63), config)
    assert aligned.state == "aligned" and aligned.quality == "valid"
    assert {item.series.venue for item in aligned.inputs} == {"binance", "okx"}
    assert any("ADR 0009" in note for note in aligned.contradictions)
    premium = classify_cross_venue(*_venues([D(1)] * 60 + [D(40)] * 3), config)
    assert premium.state == "premium_anomaly"
    assert premium.measurement("exceeds_cost") == 1
    discount = classify_cross_venue(*_venues([D(1)] * 60 + [D(-30)] * 3), config)
    assert discount.state == "discount_anomaly"
    transient = classify_cross_venue(*_venues([D(1)] * 61 + [D(40), D(1)]), config)
    assert transient.state == "transient_divergence"


def test_cross_venue_alignment_and_qualification_rules() -> None:
    first, second = _venues([D(1)] * 63)
    # Missing bars on one venue: only the trailing common run counts.
    gapped = segment(list(second.bars[:10]) + list(second.bars[11:]), "okx")
    assert classify_cross_venue(first, gapped).quality == "warm_up"
    bybit = segment(list(second.bars), "bybit")
    blocked = classify_cross_venue(first, bybit)
    assert blocked.quality == "unavailable" and "univenue only" in blocked.explanation
    assert classify_volume_share(first, bybit).quality == "unavailable"
    with pytest.raises(ValueError, match="different venues"):
        classify_cross_venue(first, segment(list(first.bars)))
    futures = visible_segment(
        list(second.bars),
        series("binance").model_copy(update={"market": "usd-m-futures"}),
        STEP,
        first.as_of,
        required=1,
        stale_after=2,
    )
    with pytest.raises(ValueError, match="Spot markets"):
        classify_cross_venue(futures, second)
    usdc = visible_segment(
        list(second.bars),
        series("okx").model_copy(update={"unit": "USDC"}),
        STEP,
        first.as_of,
        required=1,
        stale_after=2,
    )
    with pytest.raises(ValueError, match="same asset"):
        classify_cross_venue(first, usdc)
    with pytest.raises(ValueError, match="same canonical"):
        classify_cross_venue(first, segment(list(second.bars), "okx", "BTC/USDC"))


def test_cross_venue_constant_premium_uses_the_floor_and_common_run() -> None:
    first = calm(63)
    second = [candle(i, b.close + D("0.01"), venue="okx") for i, b in enumerate(first)]
    evidence = classify_cross_venue(segment(first), segment(second, "okx"))
    assert evidence.quality == "valid" and evidence.measurement("band_bps") == 2
    # Bars only on one venue: the common run starts after the newest unmatched bar.
    extra = segment(first[:5] + [candle(i, D(100)) for i in range(5, 63)])
    shifted = segment([candle(i, D(100), venue="okx") for i in range(3, 63)], "okx")
    short = classify_cross_venue(extra, shifted)
    assert short.quality == "warm_up" and "60 common bars, 63 required" in short.explanation
    assert "ADR 0009" in short.explanation


def test_volume_share_shift() -> None:
    first = calm(65)
    second = [
        candle(i, b.close, volume=D(30) if i >= 60 else D(10) + noise(i), venue="okx")
        for i, b in enumerate(first)
    ]
    evidence = classify_volume_share(segment(first), segment(second, "okx"), VolumeShareConfig())
    assert evidence.state == "shift_to_second"
    expected = D(150) / (D(150) + sum((b.base_volume for b in first[60:]), D(0)))
    assert abs(evidence.measurement("second_share") - expected) < D("1e-20")


# Controls -------------------------------------------------------------------------


def test_deduplicate_sessions_and_rates() -> None:
    bars = calm(69) + [candle(69, D(101), volume=D(50))]
    events = []
    for extra in range(3):
        shifted = [
            b.model_copy(
                update={
                    "open_at": b.open_at + extra * STEP,
                    "end_at": b.end_at + extra * STEP,
                    "available_at": b.available_at + extra * STEP,
                }
            )
            for b in bars
        ]
        events.append(classify_spike(segment(shifted)))
    kept, suppressed = deduplicate(events, cooldown=timedelta(minutes=5), quiet=frozenset({"none"}))
    assert len(kept) == 1 and suppressed == 2
    far, _ = deduplicate(events, cooldown=timedelta(seconds=30), quiet=frozenset({"none"}))
    assert len(far) == 3
    with pytest.raises(ValueError, match="ordered"):
        deduplicate(events[::-1], cooldown=STEP, quiet=frozenset())
    assert [session_of(START.replace(hour=h)) for h in (0, 8, 13, 21)] == [
        "asia",
        "europe",
        "us",
        "late",
    ]
    rates = event_rates(events, kept, key=lambda item: session_of(item.as_of))
    assert rates == {"asia": (1, 3)}
    okx = classify_spike(segment(bars, "okx"))
    both, _ = deduplicate(
        (events[0], okx), cooldown=timedelta(minutes=5), quiet=frozenset({"none"})
    )
    assert len(both) == 2  # same instrument name, different venues


# OKX adapter ----------------------------------------------------------------------

INSTRUMENT = OkxSpotInstrument("BTC-USDT", "BTC", "USDT")


def _ms(moment: datetime) -> str:
    return str(int((moment - datetime(1970, 1, 1, tzinfo=UTC)) / timedelta(milliseconds=1)))


def okx_row(index: int, confirm: str = "1", close: str = "100.5") -> list[str]:
    return [_ms(START + index * STEP), "100", "101", "99", close, "2", "200", "200", confirm]


def test_okx_page_marks_only_confirmed_closed_candles_final() -> None:
    collected = START + 3 * STEP + timedelta(seconds=1)
    payload = {"code": "0", "msg": "", "data": [okx_row(2, "0"), okx_row(1), okx_row(0)]}
    page = parse_candles(payload, INSTRUMENT, "1m", resource=CANDLES, collected_at=collected)
    assert [c.is_final for c in page.candles] == [True, True, False] and page.partial == 1
    first = page.candles[0]
    assert (first.key.venue, first.key.symbol, first.provenance.source_symbol) == (
        "okx",
        "BTC/USDT",
        "BTC-USDT",
    )
    assert not first.clock_qualified and first.available_at == collected
    early = parse_candles(
        {"code": "0", "data": [okx_row(2)]},
        INSTRUMENT,
        "1m",
        resource=CANDLES,
        collected_at=START + 2 * STEP + timedelta(seconds=30),
    )
    assert not early.candles[0].is_final
    with pytest.raises(OkxError, match="error envelope"):
        parse_candles(
            {"code": "51001", "data": []},
            INSTRUMENT,
            "1m",
            resource=CANDLES,
            collected_at=collected,
        )
    off_grid = okx_row(0)
    off_grid[0] = str(int(off_grid[0]) + 1)
    with pytest.raises(OkxError, match="UTC grid"):
        parse_candles(
            {"code": "0", "data": [off_grid]},
            INSTRUMENT,
            "1m",
            resource=CANDLES,
            collected_at=collected,
        )
    with pytest.raises(OkxError, match="conflicting"):
        parse_candles(
            {"code": "0", "data": [okx_row(0), okx_row(0, close="100.7")]},
            INSTRUMENT,
            "1m",
            resource=CANDLES,
            collected_at=collected,
        )


def test_okx_collection_walks_back_into_history(tmp_path) -> None:
    now = START + 10 * STEP + timedelta(seconds=5)
    calls = []

    def reply(request: httpx.Request) -> httpx.Response:
        path, query = request.url.path, request.url.params
        calls.append(path)
        if path.endswith("/public/time"):
            return httpx.Response(200, json={"code": "0", "data": [{"ts": _ms(now)}]})
        if path.endswith("/public/instruments"):
            data = [{"instId": "BTC-USDT", "baseCcy": "BTC", "quoteCcy": "USDT", "state": "live"}]
            return httpx.Response(200, json={"code": "0", "data": data})
        after = int(query["after"])
        opens = [i for i in range(11) if int(_ms(START + i * STEP)) < after]
        if path == CANDLES:
            rows = [okx_row(i, "0" if i == 10 else "1") for i in sorted(opens, reverse=True)[:4]]
        else:
            assert path == HISTORY_CANDLES
            rows = [okx_row(i) for i in sorted(opens, reverse=True)[:3] if i != 4]
        return httpx.Response(200, json={"code": "0", "data": rows})

    async def run():
        store = SQLiteCandleStore(tmp_path / "okx.sqlite")
        settings = OkxSettings(spacing_seconds=0.1)
        async with OkxSpotClient(settings, transport=httpx.MockTransport(reply)) as client:
            report = await collect(client, store, "BTC/USDT", "1m", START, START + 11 * STEP)
        return store, report

    store, report = asyncio.run(run())
    finals = [r for r in store.read_series("okx", "spot", "BTC/USDT", "1m") if r.is_final]
    assert [r.key.open_time for r in finals] == [START + i * STEP for i in range(10) if i != 4]
    assert report.partial == 1 and report.missing_opens == 1
    assert calls.count(CANDLES) == 1 and calls.count(HISTORY_CANDLES) >= 2
    assert json.loads(json.dumps(report.symbol)) == "BTC/USDT"


def test_okx_rate_limit_code_is_retried_and_errors_are_sanitized() -> None:
    attempts = 0

    def reply(request: httpx.Request) -> httpx.Response:
        nonlocal attempts
        attempts += 1
        if attempts == 1:
            return httpx.Response(200, json={"code": "50011", "msg": "Too Many Requests"})
        return httpx.Response(500, text="secret body")

    async def run():
        settings = OkxSettings(spacing_seconds=0.1, max_retries=1, backoff_seconds=0.01)
        async with OkxSpotClient(settings, transport=httpx.MockTransport(reply)) as client:
            await client.server_time()

    with pytest.raises(OkxError) as error:
        asyncio.run(run())
    assert attempts == 2 and "secret" not in str(error.value) and "HTTP 500" in str(error.value)
