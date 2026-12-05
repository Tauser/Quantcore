"""Select the contiguous candle segment that is visible at a decision cutoff."""

from collections.abc import Sequence
from dataclasses import dataclass
from datetime import datetime, timedelta

from pydantic import TypeAdapter

from quantcore.domain.ohlcv import UTCTimestamp
from quantcore.intelligence.evidence import EvidenceInput, EvidenceQuality
from quantcore.quantitative.contracts import SeriesId
from quantcore.quantitative.indicator_types import IndicatorBar

_TIMESTAMP = TypeAdapter[datetime](UTCTimestamp)


@dataclass(frozen=True, slots=True)
class Segment:
    """Trailing contiguous bars known at ``as_of`` and why it may be unusable."""

    series: SeriesId
    step: timedelta
    as_of: datetime
    bars: tuple[IndicatorBar, ...]
    quality: EvidenceQuality
    truncated_by_gap: bool

    def evidence_input(self) -> EvidenceInput:
        return EvidenceInput(
            series=self.series,
            step=self.step,
            window_start=self.bars[0].open_at,
            window_end=self.bars[-1].end_at,
            available_at=max(bar.available_at for bar in self.bars),
            count=len(self.bars),
        )

    def references(self) -> tuple[str, ...]:
        return tuple(dict.fromkeys(bar.reference for bar in self.bars))


def visible_segment(
    bars: Sequence[IndicatorBar],
    series: SeriesId,
    step: timedelta,
    as_of: datetime,
    *,
    required: int,
    stale_after: int,
) -> Segment:
    """Keep bars available by ``as_of`` and the trailing run without cadence gaps.

    Bars must be strictly ordered, use the declared cadence and close by the cutoff;
    anything else is a caller error that requires replay instead of silent repair.
    A bar that exists but is not yet available is treated as missing knowledge.
    """

    cutoff = _TIMESTAMP.validate_python(as_of)
    if step <= timedelta(0) or required < 1 or stale_after < 1:
        raise ValueError("positive cadence, requirement and staleness are required")
    for previous, bar in zip(bars, bars[1:], strict=False):
        if bar.open_at < previous.end_at or (bar.open_at - previous.end_at) % step:
            raise ValueError("bars must be ordered, unique and aligned to the cadence")
    for bar in bars:
        if bar.end_at - bar.open_at != step:
            raise ValueError("bar duration differs from the series cadence")
        if bar.end_at > cutoff:
            raise ValueError("bar closes after the cutoff")
    visible = [bar for bar in bars if bar.available_at <= cutoff]
    run: list[IndicatorBar] = []
    gap = False
    for bar in visible:
        if run and bar.open_at != run[-1].end_at:
            run.clear()
            gap = True
        run.append(bar)
    segment = tuple(run)
    if not segment:
        quality: EvidenceQuality = "unavailable"
    elif cutoff >= segment[-1].end_at + step * stale_after:
        quality = "stale"
    elif len(segment) < required:
        quality = "gap" if gap else "warm_up"
    else:
        quality = "valid"
    return Segment(series, step, cutoff, segment, quality, gap)
