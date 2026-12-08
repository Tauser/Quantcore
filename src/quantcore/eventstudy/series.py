"""Candle series with O(1) window statistics, covariates and the outcome measures.

A series is a contiguous grid of final candles of one cadence; a slot without a candle
is a gap, and a window touching a gap has no statistic (never interpolated). The
per-bar return is ``close / open - 1`` (window independent, so windows are sums of
prefix differences). ``avail`` is a running maximum of the availability times: a window
is considered visible only when that maximum is within the cutoff, which can only be
too conservative, never optimistic.
"""

import bisect
import hashlib
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from decimal import Decimal, localcontext

from quantcore.execution.model import CONTEXT
from quantcore.intelligence.anomaly_controls import session_of
from quantcore.quantitative.indicator_types import IndicatorBar

from .contracts import HypothesisProtocol, OutcomeKind

ExtraCovariate = Callable[[str, datetime], str | None]
MIN_BAND_SAMPLES = 30


class SeriesError(ValueError):
    """The candles are not a clean, aligned, strictly ordered series."""


@dataclass(frozen=True, slots=True)
class Win:
    """Statistics of a fully present window of candles."""

    bars: int
    first_open: Decimal
    last_close: Decimal
    variance: Decimal
    volume: Decimal
    avail: datetime

    @property
    def simple_return(self) -> Decimal:
        return self.last_close / self.first_open - 1


class SeriesView:
    """Aligned candles of one series with prefix sums over the full grid."""

    def __init__(self, key: str, bars: Sequence[IndicatorBar], step: timedelta) -> None:
        if not bars:
            raise SeriesError("a series needs at least one candle")
        self.key = key
        self.step = step
        self._hash = hashlib.sha256(
            "\n".join(
                f"{b.open_at.isoformat()}|{b.available_at.isoformat()}|{b.open}|{b.high}|{b.low}"
                f"|{b.close}|{b.base_volume}"
                for b in bars
            ).encode()
        ).hexdigest()
        self.first = bars[0].open_at
        previous = None
        for bar in bars:
            if bar.end_at - bar.open_at != step or (bar.open_at - self.first) % step:
                raise SeriesError("candles must match the cadence and one grid")
            if previous is not None and bar.open_at <= previous:
                raise SeriesError("candles must be strictly ordered by open time")
            previous = bar.open_at
        n = (bars[-1].open_at - self.first) // step + 1
        self.n = n
        self.last_end = self.first + step * n
        self._open: list[Decimal | None] = [None] * n
        self._close: list[Decimal | None] = [None] * n
        self._present = [0] * (n + 1)
        self._var = [Decimal(0)] * (n + 1)
        self._vol = [Decimal(0)] * (n + 1)
        self._avail: list[datetime] = [bars[0].available_at] * n
        by_slot = {(bar.open_at - self.first) // step: bar for bar in bars}
        running = bars[0].available_at
        with localcontext(CONTEXT):
            for i in range(n):
                slot = by_slot.get(i)
                if slot is None:
                    self._present[i + 1] = self._present[i]
                    self._var[i + 1] = self._var[i]
                    self._vol[i + 1] = self._vol[i]
                else:
                    self._open[i], self._close[i] = slot.open, slot.close
                    ret = slot.close / slot.open - 1
                    self._present[i + 1] = self._present[i] + 1
                    self._var[i + 1] = self._var[i] + ret * ret
                    self._vol[i + 1] = self._vol[i] + slot.base_volume
                    running = max(running, slot.available_at)
                self._avail[i] = running

    def ceil(self, moment: datetime) -> datetime:
        """First grid time at or after ``moment``."""

        if moment <= self.first:
            return self.first
        slots = -((self.first - moment) // self.step)
        return self.first + self.step * slots

    def window(self, start: datetime, end: datetime) -> Win | None:
        """Statistics of ``[start, end)``, or ``None`` off the grid, outside or with a gap."""

        if (start - self.first) % self.step or (end - start) % self.step or not start < end:
            return None
        a, b = (start - self.first) // self.step, (end - self.first) // self.step
        if a < 0 or b > self.n or self._present[b] - self._present[a] != b - a:
            return None
        first_open, last_close = self._open[a], self._close[b - 1]
        if first_open is None or last_close is None:
            return None
        return Win(
            b - a,
            first_open,
            last_close,
            self._var[b] - self._var[a],
            self._vol[b] - self._vol[a],
            self._avail[b - 1],
        )

    def digest_parts(self) -> list[str]:
        return [f"{self.key}|{self.first.isoformat()}|{self.n}|{self._hash}"]


def _hours(span: timedelta) -> Decimal:
    return Decimal(int(span.total_seconds())) / 3600


@dataclass(frozen=True, slots=True)
class Measured:
    """Outcome of one window and the estimation-mean expectation, if the kind has one."""

    value: Decimal
    expected: Decimal


def measure(
    view: SeriesView,
    kind: OutcomeKind,
    t0: datetime,
    horizon: timedelta,
    protocol: HypothesisProtocol,
) -> Measured | str:
    """Outcome at ``t0`` over ``horizon`` or the exclusion reason that blocks it."""

    est_end = t0 - protocol.estimation_gap
    est = view.window(est_end - protocol.estimation_length, est_end)
    if est is None or est.avail > t0 + protocol.outcome_delay:
        return "estimation_unavailable"
    post = view.window(t0, t0 + horizon)
    if post is None or post.avail > t0 + horizon + protocol.outcome_delay:
        return "outcome_unavailable"
    with localcontext(CONTEXT):
        match kind:
            case "forward_return":
                bar_mean = est.simple_return / est.bars
                return Measured(post.simple_return, bar_mean * post.bars)
            case "abs_forward_return":
                return Measured(abs(post.simple_return), Decimal(0))
            case "variance_ratio" | "volume_ratio":
                before, after = (
                    (est.variance, post.variance)
                    if kind == "variance_ratio"
                    else (est.volume, post.volume)
                )
                if before <= 0:
                    return "estimation_unavailable"
                rate_before = before / _hours(protocol.estimation_length)
                return Measured(after / _hours(horizon) / rate_before - 1, Decimal(0))
    raise AssertionError(kind)


@dataclass(frozen=True)
class Covariates:
    """Covariates known at ``t0`` from the estimation window, with development-only cuts.

    ``session`` is the fixed UTC block of ``t0``. ``volatility`` and ``volume`` are the
    tercile (low/mid/high) of the estimation window's rate against cuts fitted only on
    development times of the same series, so no holdout information sets a band. Other
    covariates (a regime label, for instance) come from ``extra`` callables.
    """

    cuts: Mapping[str, tuple[tuple[Decimal, Decimal], tuple[Decimal, Decimal]]]
    protocol: HypothesisProtocol
    views: Mapping[str, SeriesView]
    extra: Mapping[str, ExtraCovariate] = field(default_factory=dict)

    @staticmethod
    def fit(
        views: Mapping[str, SeriesView],
        protocol: HypothesisProtocol,
        extra: Mapping[str, ExtraCovariate] | None = None,
    ) -> Covariates:
        cuts: dict[str, tuple[tuple[Decimal, Decimal], tuple[Decimal, Decimal]]] = {}
        stride = protocol.step * protocol.control_stride
        for key, view in views.items():
            volatility: list[Decimal] = []
            volume: list[Decimal] = []
            t0 = view.ceil(view.first + protocol.estimation_gap + protocol.estimation_length)
            while t0 + protocol.horizon <= protocol.development_end:
                rates = _rates(view, t0, protocol)
                if rates is not None:
                    volatility.append(rates[0])
                    volume.append(rates[1])
                t0 += stride
            if len(volatility) >= MIN_BAND_SAMPLES:
                cuts[key] = (_terciles(volatility), _terciles(volume))
        return Covariates(cuts, protocol, views, extra or {})

    def at(self, key: str, t0: datetime) -> dict[str, str] | None:
        """Declared control covariates at ``t0``; ``None`` when any is unavailable."""

        found: dict[str, str] = {}
        for name in self.protocol.controls:
            if name == "session":
                found[name] = session_of(t0)
            elif name == "daytype":
                found[name] = "weekend" if t0.weekday() >= 5 else "weekday"
            elif name in ("volatility", "volume"):
                view = self.views.get(key)
                rates = _rates(view, t0, self.protocol) if view is not None else None
                if rates is None or key not in self.cuts:
                    return None
                cut = self.cuts[key][0 if name == "volatility" else 1]
                value = rates[0 if name == "volatility" else 1]
                found[name] = _band(value, cut)
            else:
                getter = self.extra.get(name)
                label = getter(key, t0) if getter is not None else None
                if label is None:
                    return None
                found[name] = label
        return found


def _rates(
    view: SeriesView, t0: datetime, protocol: HypothesisProtocol
) -> tuple[Decimal, Decimal] | None:
    end = t0 - protocol.estimation_gap
    est = view.window(end - protocol.estimation_length, end)
    if est is None or est.avail > t0 + protocol.outcome_delay:
        return None
    hours = _hours(protocol.estimation_length)
    with localcontext(CONTEXT):
        return est.variance / hours, est.volume / hours


def _terciles(values: list[Decimal]) -> tuple[Decimal, Decimal]:
    ordered = sorted(values)
    return ordered[len(ordered) // 3], ordered[2 * len(ordered) // 3]


def _band(value: Decimal, cuts: tuple[Decimal, Decimal]) -> str:
    return "low" if value < cuts[0] else ("mid" if value < cuts[1] else "high")


def nearest(times: Sequence[datetime], moment: datetime, count: int) -> list[int]:
    """Indices of the ``count`` times nearest to ``moment`` (earlier first on ties)."""

    at = bisect.bisect_left(times, moment)
    lo, hi = at - 1, at
    picked: list[int] = []
    while len(picked) < count and (lo >= 0 or hi < len(times)):
        if hi >= len(times) or (lo >= 0 and moment - times[lo] <= times[hi] - moment):
            picked.append(lo)
            lo -= 1
        else:
            picked.append(hi)
            hi += 1
    return picked
