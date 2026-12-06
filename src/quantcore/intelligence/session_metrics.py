"""Descriptive session, overlap, seasonality and event-window statistics.

Everything here describes visible candles; nothing is a forecast. Windows are
half-open ``[start, end)`` in UTC and must align to the candle cadence. A window is
``valid`` only when every candle inside it closed and was available by the cutoff:
a window still open at the cutoff is ``insufficient`` and a missing candle is a
``gap``, so partial sessions are never compared with full ones.

Per-hour rates (volume per hour, variance per hour) make windows of different
lengths comparable, such as an overlap of two hours and a session of eight.
"""

from collections import defaultdict
from collections.abc import Callable, Hashable, Iterable, Sequence
from dataclasses import dataclass
from datetime import datetime, timedelta
from decimal import Decimal
from typing import Annotated

from pydantic import BaseModel, ConfigDict, Field, TypeAdapter

from quantcore.domain.ohlcv import ExactDecimal, UTCTimestamp
from quantcore.intelligence.anomaly_candles import median
from quantcore.intelligence.engine import Finding, Method, classify, nearest_margin
from quantcore.intelligence.evidence import EvidenceQuality, MarketEvidence
from quantcore.intelligence.market_calendar import ScheduledEvent, latest_versions
from quantcore.intelligence.segment import Segment
from quantcore.intelligence.session_calendar import CONVENTIONS, window_intervals
from quantcore.quantitative.indicator_types import IndicatorBar, MissingInput, WarmUp

_TIMESTAMP = TypeAdapter[datetime](UTCTimestamp)
_HOUR = timedelta(hours=1)


@dataclass(frozen=True, slots=True)
class WindowStats:
    """Descriptive statistics of the candles of one window, or why it abstains."""

    label: str
    start: datetime
    end: datetime
    expected: int
    observed: int
    quality: EvidenceQuality
    simple_return: Decimal | None = None
    realized_variance: Decimal | None = None
    range_ratio: Decimal | None = None
    base_volume: Decimal | None = None
    quote_volume: Decimal | None = None

    @property
    def hours(self) -> Decimal:
        return Decimal((self.end - self.start) // timedelta(seconds=1)) / 3600

    @property
    def volume_per_hour(self) -> Decimal | None:
        return None if self.base_volume is None else self.base_volume / self.hours

    @property
    def variance_per_hour(self) -> Decimal | None:
        return None if self.realized_variance is None else self.realized_variance / self.hours


def _bar_returns(bars: Sequence[IndicatorBar]) -> list[Decimal]:
    previous = bars[0].open
    returns = []
    for bar in bars:
        returns.append(bar.close / previous - 1)
        previous = bar.close
    return returns


def window_stats(
    bars: Sequence[IndicatorBar],
    step: timedelta,
    start: datetime,
    end: datetime,
    as_of: datetime,
    label: str = "window",
) -> WindowStats:
    """Statistics of ``[start, end)`` from candles of cadence ``step`` visible at ``as_of``.

    Unordered or duplicated candles are a caller error. Boundaries off the candle
    grid abstain as ``domain``.
    """

    start, end, cutoff = (_TIMESTAMP.validate_python(t) for t in (start, end, as_of))
    if step <= timedelta(0) or not start < end:
        raise ValueError("window must be nonempty with a positive cadence")
    for previous, bar in zip(bars, bars[1:], strict=False):
        if bar.open_at < previous.end_at or (bar.open_at - previous.open_at) % step:
            raise ValueError("bars must be ordered, unique and aligned to the cadence")
    if (end - start) % step or (bars and (start - bars[0].open_at) % step):
        # A boundary between candles (an event at 14:30 with 1h candles) is not
        # measurable at this cadence: abstain instead of shifting the window.
        return WindowStats(label, start, end, 0, 0, "domain")
    expected = (end - start) // step
    present = [bar for bar in bars if start <= bar.open_at and bar.end_at <= end]
    inside = [bar for bar in present if bar.available_at <= cutoff]
    if end > cutoff or len(inside) < len(present):
        # Still open, or candles that exist but were not yet available.
        return WindowStats(label, start, end, expected, len(inside), "insufficient")
    if len(inside) != expected:
        return WindowStats(label, start, end, expected, len(inside), "gap")
    returns = _bar_returns(inside)
    quotes = [bar.quote_volume for bar in inside]
    return WindowStats(
        label,
        start,
        end,
        expected,
        len(inside),
        "valid",
        simple_return=inside[-1].close / inside[0].open - 1,
        realized_variance=sum((r * r for r in returns), Decimal(0)),
        range_ratio=max(b.high for b in inside) / min(b.low for b in inside) - 1,
        base_volume=sum((b.base_volume for b in inside), Decimal(0)),
        quote_volume=None if None in quotes else sum((q for q in quotes if q), Decimal(0)),
    )


@dataclass(frozen=True, slots=True)
class LabelSummary:
    """Mean per-hour activity of the valid windows that share one label."""

    label: str
    windows: int
    abstained: int
    mean_abs_return: Decimal | None
    mean_volume_per_hour: Decimal | None
    mean_variance_per_hour: Decimal | None


def _mean(values: Sequence[Decimal]) -> Decimal | None:
    return sum(values, Decimal(0)) / len(values) if values else None


def summarize_by_label(stats: Iterable[WindowStats]) -> tuple[LabelSummary, ...]:
    grouped: dict[str, list[WindowStats]] = defaultdict(list)
    for item in stats:
        grouped[item.label].append(item)
    summaries = []
    for label in sorted(grouped):
        valid = [s for s in grouped[label] if s.quality == "valid"]
        summaries.append(
            LabelSummary(
                label,
                len(valid),
                len(grouped[label]) - len(valid),
                _mean([abs(s.simple_return) for s in valid if s.simple_return is not None]),
                _mean([s.volume_per_hour for s in valid if s.volume_per_hour is not None]),
                _mean([s.variance_per_hour for s in valid if s.variance_per_hour is not None]),
            )
        )
    return tuple(summaries)


@dataclass(frozen=True, slots=True)
class Bucket:
    """Seasonality bucket: per-candle means over the candles that share a key."""

    key: Hashable
    candles: int
    mean_return: Decimal
    mean_abs_return: Decimal
    mean_volume: Decimal
    mean_range: Decimal


def seasonality(
    bars: Iterable[IndicatorBar], key: Callable[[IndicatorBar], Hashable], as_of: datetime
) -> tuple[Bucket, ...]:
    """Per-candle means grouped by ``key`` (hour of day, weekday, session label)."""

    cutoff = _TIMESTAMP.validate_python(as_of)
    grouped: dict[Hashable, list[IndicatorBar]] = defaultdict(list)
    for bar in bars:
        if bar.available_at <= cutoff:
            grouped[key(bar)].append(bar)
    buckets = []
    for name, items in grouped.items():
        returns = [bar.close / bar.open - 1 for bar in items]
        count = len(items)
        buckets.append(
            Bucket(
                name,
                count,
                sum(returns, Decimal(0)) / count,
                sum((abs(r) for r in returns), Decimal(0)) / count,
                sum((bar.base_volume for bar in items), Decimal(0)) / count,
                sum((bar.high / bar.low - 1 for bar in items), Decimal(0)) / count,
            )
        )
    return tuple(sorted(buckets, key=lambda b: str(b.key)))


@dataclass(frozen=True, slots=True)
class EventWindow:
    """Candles before and after one scheduled event, and whether others overlap it."""

    event_id: str
    pre: WindowStats
    post: WindowStats
    overlapping: tuple[str, ...]

    @property
    def volume_ratio(self) -> Decimal | None:
        if self.pre.base_volume and self.post.base_volume is not None:
            return self.post.base_volume / self.pre.base_volume
        return None

    @property
    def variance_ratio(self) -> Decimal | None:
        if self.pre.realized_variance and self.post.realized_variance is not None:
            return self.post.realized_variance / self.pre.realized_variance
        return None


def event_windows(
    bars: Sequence[IndicatorBar],
    step: timedelta,
    events: Sequence[ScheduledEvent],
    before: timedelta,
    after: timedelta,
    as_of: datetime,
) -> tuple[EventWindow, ...]:
    """Pre/post windows of the events known by ``as_of``, one per event id.

    Pass events from ``market_calendar.current_events`` so that events a later
    revision removed are excluded. Events not yet known at the cutoff are skipped;
    a window that is still open abstains. ``overlapping`` names the other events
    whose windows intersect it, so their effects are not attributed to one event.
    """

    if before <= timedelta(0) or after <= timedelta(0):
        raise ValueError("event windows need positive sides")
    cutoff = _TIMESTAMP.validate_python(as_of)
    known = latest_versions(events, cutoff)
    found = []
    for event in known:
        at = event.scheduled_at
        others = tuple(
            o.event_id
            for o in known
            if o.event_id != event.event_id
            and o.scheduled_at - before < at + after
            and at - before < o.scheduled_at + after
        )
        found.append(
            EventWindow(
                event.event_id,
                window_stats(bars, step, at - before, at, cutoff, f"{event.event_id}:pre"),
                window_stats(bars, step, at, at + after, cutoff, f"{event.event_id}:post"),
                others,
            )
        )
    return tuple(found)


SESSION_ACTIVITY = Method(
    "session", "session-activity", "1", frozenset({"elevated", "typical", "subdued"})
)
_Frozen = ConfigDict(frozen=True, extra="forbid", strict=True)


class SessionActivityConfig(BaseModel):
    """Compare the last completed session with the previous ones of the same name."""

    model_config = _Frozen

    convention: str = "local-business-hours/v1"
    session: str = "us"
    baseline: Annotated[int, Field(ge=3)] = 10
    high: Annotated[ExactDecimal, Field(gt=1)] = Decimal(2)
    low: Annotated[ExactDecimal, Field(gt=0, lt=1)] = Decimal("0.5")


def _band(ratio: Decimal, config: SessionActivityConfig) -> str:
    if ratio >= config.high:
        return "elevated"
    if ratio <= config.low:
        return "subdued"
    return "typical"


def _activity_rule(config: SessionActivityConfig) -> Callable[[Segment], Finding]:
    convention = CONVENTIONS[config.convention]
    if config.session not in {w.name for w in convention.windows}:
        raise ValueError(f"{config.session} is not a window of {config.convention}")

    def rule(segment: Segment) -> Finding:
        first, last = segment.bars[0].open_at, segment.bars[-1].end_at
        windows = [
            w
            for w in window_intervals(convention, first, last)
            if w.name == config.session and first <= w.start and w.end <= last
        ]
        if len(windows) < config.baseline + 1:
            raise WarmUp(f"{len(windows)} complete sessions, {config.baseline + 1} required")
        stats = [
            window_stats(segment.bars, segment.step, w.start, w.end, segment.as_of, w.name)
            for w in windows[-config.baseline - 1 :]
        ]
        if any(s.quality != "valid" for s in stats):
            raise MissingInput("a session window is incomplete")
        volumes = [s.volume_per_hour for s in stats]
        variances = [s.variance_per_hour for s in stats]
        if None in volumes or None in variances:
            raise MissingInput("session statistics are missing")
        current, base = stats[-1], stats[:-1]
        base_volume = median([s.base_volume / s.hours for s in base if s.base_volume is not None])
        base_variance = median(
            [s.realized_variance / s.hours for s in base if s.realized_variance is not None]
        )
        if not base_volume or not base_variance:
            raise ValueError("baseline sessions have no volume or no variance")
        assert current.volume_per_hour is not None and current.variance_per_hour is not None
        volume_ratio = current.volume_per_hour / base_volume
        variance_ratio = current.variance_per_hour / base_variance
        state = _band(volume_ratio, config)
        other = _band(variance_ratio, config)
        contradictions = (
            (f"variance ratio is {other} while volume is {state}",) if other != state else ()
        )
        return Finding(
            state,
            (
                f"{config.session} session {current.start.isoformat()}..{current.end.isoformat()} "
                f"volume per hour is {volume_ratio:.3f}x the median of {len(base)} prior "
                f"{config.session} sessions ({config.convention}, a convention, not exchange hours)"
            ),
            {
                "volume_ratio": (volume_ratio, "ratio"),
                "variance_ratio": (variance_ratio, "ratio"),
                "session_hours": (current.hours, "hours"),
                "baseline_sessions": (Decimal(len(base)), "count"),
            },
            margin=nearest_margin(volume_ratio, (config.low, config.high), Decimal(1)),
            contradictions=contradictions,
        )

    return rule


def classify_session_activity(
    segment: Segment, config: SessionActivityConfig | None = None
) -> MarketEvidence:
    """Volume of the last completed conventional session against its own history."""

    config = config or SessionActivityConfig()
    return classify(segment, SESSION_ACTIVITY, config, _activity_rule(config))
