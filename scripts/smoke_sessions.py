"""F3.5 smoke: sessions, crypto boundaries and exchange events on real Binance Spot candles.

Research only and descriptive. ``--db`` holds a Binance Spot backfill of 5m candles
(plus 1d and 1w candles for the boundary check). The backfill was collected after the
fact, so the walk-forward evidence assumes each candle became visible ``_DELAY``
after its close; descriptive tables use the real receipt times.

Exchange events come from the official calendar versions (ADR 0010). They were
read in December 2026, so a strict point-in-time replay of an earlier sample sees no
calendar at all; event tables are reported as retrospective (hindsight) and the
point-in-time count is reported next to them.
"""

import argparse
import json
from collections import Counter
from datetime import date, datetime, timedelta
from decimal import Decimal
from hashlib import sha256
from pathlib import Path
from statistics import median

from quantcore.domain.ohlcv import OHLCVCandle
from quantcore.intelligence.market_calendar import ScheduledEvent, scheduled_events
from quantcore.intelligence.market_calendars_data import official_registry
from quantcore.intelligence.segment import visible_segment
from quantcore.intelligence.session_calendar import (
    LOCAL_BUSINESS_HOURS,
    UTC_BLOCKS,
    CryptoPeriod,
    SessionConvention,
    crypto_period,
    local_instant,
    segments,
    tzdata_version,
    window_intervals,
)
from quantcore.intelligence.session_metrics import (
    SessionActivityConfig,
    classify_session_activity,
    event_windows,
    seasonality,
    summarize_by_label,
    window_stats,
)
from quantcore.market_data.sqlite import SQLiteCandleStore
from quantcore.quantitative.contracts import SeriesId
from quantcore.quantitative.indicator_types import IndicatorBar

STEP = timedelta(minutes=5)
_DELAY = timedelta(seconds=2)
_HISTORY_DAYS = 15
_EVENT_SIDE = timedelta(minutes=30)


def _bars(
    store: SQLiteCandleStore, symbol: str, timeframe: str, assumed: bool
) -> list[IndicatorBar]:
    bars = []
    for row in store.read_series("binance", "spot", symbol, timeframe):
        if not row.is_final:
            continue
        received = row.provenance.collected_at if isinstance(row, OHLCVCandle) else row.available_at
        bars.append(
            IndicatorBar(
                open_at=row.key.open_time,
                end_at=row.end_time,
                available_at=row.end_time + _DELAY if assumed else max(received, row.end_time),
                open=row.open,
                high=row.high,
                low=row.low,
                close=row.close,
                base_volume=row.volume,
                reference=f"binance:{symbol}:{timeframe}:{row.key.open_time.isoformat()}",
            )
        )
    return bars


def _series(symbol: str) -> SeriesId:
    return SeriesId(
        venue="binance",
        market="spot",
        instrument=symbol,
        source="sqlite-candles",
        dataset="final-ohlcv-5m",
        version="1",
        unit=symbol.split("/")[1],
    )


def _num(value: Decimal | None, places: int = 6) -> str | None:
    return None if value is None else f"{value:.{places}E}"


def _boundaries(store: SQLiteCandleStore, symbol: str) -> dict[str, object]:
    result: dict[str, object] = {}
    checks: tuple[tuple[str, CryptoPeriod], ...] = (("1d", "day"), ("1w", "week"))
    for timeframe, period in checks:
        rows = _bars(store, symbol, timeframe, False)
        mismatched = [
            b.open_at.isoformat()
            for b in rows
            if crypto_period(b.open_at, period) != (b.open_at, b.end_at)
        ]
        result[timeframe] = {"candles": len(rows), "mismatched": mismatched}
    return result


def _session_table(
    bars: list[IndicatorBar],
    convention: SessionConvention,
    start: datetime,
    end: datetime,
    as_of: datetime,
) -> dict[str, object]:
    pieces = segments(convention, start, end)
    stats = [window_stats(bars, STEP, p.start, p.end, as_of, p.name) for p in pieces]
    return {
        s.label: {
            "windows": s.windows,
            "abstained": s.abstained,
            "mean_abs_return": _num(s.mean_abs_return),
            "volume_per_hour": _num(s.mean_volume_per_hour),
            "variance_per_hour": _num(s.mean_variance_per_hour),
        }
        for s in summarize_by_label(stats)
    }


def _dst(start: datetime, end: datetime) -> dict[str, object]:
    starts: Counter[str] = Counter()
    for item in window_intervals(LOCAL_BUSINESS_HOURS, start, end):
        if start <= item.start and item.end <= end:
            starts[f"{item.name}@{item.start:%H:%M}Z"] += 1
    return dict(sorted(starts.items()))


def _events(
    bars: list[IndicatorBar], events: tuple[ScheduledEvent, ...], as_of: datetime
) -> dict[str, object]:
    # Hindsight: the cutoff moves past the calendar knowledge time (retrospective).
    as_of = max(as_of, *(e.known_at for e in events))
    windows = event_windows(bars, STEP, events, _EVENT_SIDE, _EVENT_SIDE, as_of)
    groups: dict[str, list[Decimal]] = {}
    variance: dict[str, list[Decimal]] = {}
    qualities: Counter[str] = Counter()
    for item, event in zip(windows, events, strict=True):
        key = f"{event.exchange}:{event.phase}:{event.kind}" + (
            ":early" if event.early_close else ""
        )
        qualities[f"{item.pre.quality}/{item.post.quality}"] += 1
        if item.volume_ratio is not None and item.variance_ratio is not None:
            groups.setdefault(key, []).append(item.volume_ratio)
            variance.setdefault(key, []).append(item.variance_ratio)
    return {
        "events": len(windows),
        "with_overlap": sum(1 for w in windows if w.overlapping),
        "window_quality": dict(qualities),
        "median_volume_ratio_post_pre": {k: _num(Decimal(median(v)), 3) for k, v in groups.items()},
        "median_variance_ratio_post_pre": {
            k: _num(Decimal(median(v)), 3) for k, v in variance.items()
        },
        "count": {k: len(v) for k, v in groups.items()},
    }


def _placebo(bars: list[IndicatorBar], days: list[date], as_of: datetime) -> dict[str, object]:
    """Same clock time as the NYSE open on closure days, where no open happened."""

    nyse = official_registry().latest("XNYS")
    result = {}
    for day in days:
        at = local_instant(day, nyse.phases[0].open, nyse.zone)
        pre = window_stats(bars, STEP, at - _EVENT_SIDE, at, as_of)
        post = window_stats(bars, STEP, at, at + _EVENT_SIDE, as_of)
        ratio = (
            post.base_volume / pre.base_volume
            if pre.base_volume and post.base_volume is not None
            else None
        )
        result[day.isoformat()] = {"at": at.isoformat(), "volume_ratio_post_pre": _num(ratio, 3)}
    return result


def _activity(bars: list[IndicatorBar], symbol: str, start: datetime, end: datetime) -> object:
    report = {}
    for session in ("asia", "europe", "us"):
        config = SessionActivityConfig(session=session)
        states: Counter[str] = Counter()
        fingerprints = []
        day = start + timedelta(days=_HISTORY_DAYS)
        while day <= end:
            visible = [
                b
                for b in bars
                if day - timedelta(days=_HISTORY_DAYS) <= b.open_at and b.end_at <= day
            ]
            segment = visible_segment(
                visible, _series(symbol), STEP, day, required=1, stale_after=2
            )
            evidence = classify_session_activity(segment, config)
            states[
                evidence.state if evidence.quality == "valid" else f"abstained:{evidence.quality}"
            ] += 1
            fingerprints.append(evidence.fingerprint())
            if evidence.quality == "valid" and evidence.contradictions:
                states["with_contradiction"] += 1
            day += timedelta(days=1)
        replay = classify_session_activity(segment, config).fingerprint()
        if replay != fingerprints[-1]:
            raise ValueError("session activity replay differs")
        report[session] = {"cutoffs": sum(1 for _ in fingerprints), "states": dict(states)}
    return report


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--db", type=Path, required=True)
    parser.add_argument("--symbol", action="append", required=True)
    parser.add_argument("--start", type=datetime.fromisoformat, required=True)
    parser.add_argument("--end", type=datetime.fromisoformat, required=True)
    args = parser.parse_args()
    if args.start.utcoffset() is None or args.end.utcoffset() is None:
        parser.error("--start and --end need an explicit time zone")
    if args.end - args.start < timedelta(days=_HISTORY_DAYS + 1):
        parser.error(f"the interval must exceed {_HISTORY_DAYS + 1} days")
    store = SQLiteCandleStore(args.db)
    registry = official_registry()
    first, last = args.start.date(), (args.end - timedelta(seconds=1)).date()
    events = tuple(
        sorted(
            (
                *scheduled_events(registry.latest("XNYS"), first, last),
                *scheduled_events(registry.latest("XTKS"), first, last),
            ),
            key=lambda e: (e.scheduled_at, e.event_id),
        )
    )
    pit_known = sum(1 for e in events if registry.at(e.exchange, e.scheduled_at) is not None)
    report: dict[str, object] = {
        "database_sha256": sha256(args.db.read_bytes()).hexdigest(),
        "tzdata": tzdata_version(),
        "interval": [args.start.isoformat(), args.end.isoformat()],
        "calendars": {e: registry.latest(e).key for e in registry.exchanges()},
        "events_retrospective": len(events),
        "events_known_point_in_time": pit_known,
        "dst_window_starts": _dst(args.start, args.end),
        "availability": {
            "descriptive_tables": "real receipt times (backfill collected after the fact)",
            "session_activity_walk_forward": f"assumed close + {_DELAY.total_seconds()} s",
            "exchange_events": "retrospective: calendars read after the sample",
        },
    }
    for symbol in args.symbol:
        real = [b for b in _bars(store, symbol, "5m", False) if args.start <= b.open_at < args.end]
        assumed = [
            b for b in _bars(store, symbol, "5m", True) if args.start <= b.open_at < args.end
        ]
        as_of = max(b.available_at for b in real)
        expected = (args.end - args.start) // STEP
        hours = seasonality(real, lambda b: b.open_at.hour, as_of)
        weekdays = seasonality(real, lambda b: b.open_at.weekday(), as_of)
        report[symbol] = {
            "candles": len(real),
            "expected": expected,
            "boundaries": _boundaries(store, symbol),
            "sessions_local_business_hours": _session_table(
                real, LOCAL_BUSINESS_HOURS, args.start, args.end, as_of
            ),
            "sessions_utc_blocks": _session_table(real, UTC_BLOCKS, args.start, args.end, as_of),
            "hour_of_day": {
                str(b.key): {
                    "abs_return": _num(b.mean_abs_return, 3),
                    "volume": _num(b.mean_volume, 3),
                }
                for b in hours
            },
            "weekday": {
                str(b.key): {
                    "abs_return": _num(b.mean_abs_return, 3),
                    "volume": _num(b.mean_volume, 3),
                }
                for b in weekdays
            },
            "exchange_events_retrospective": _events(real, events, as_of),
            "nyse_closure_placebo_retrospective": _placebo(
                real,
                [c.day for c in registry.latest("XNYS").closures if first <= c.day <= last],
                as_of,
            ),
            "session_activity_walk_forward": _activity(assumed, symbol, args.start, args.end),
        }
    print(json.dumps(report, indent=1, sort_keys=True, default=str))


if __name__ == "__main__":
    main()
