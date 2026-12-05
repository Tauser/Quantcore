"""Causal rolling windows over aligned, ordered input samples."""

from collections import deque
from collections.abc import Iterable, Iterator
from datetime import datetime
from decimal import Decimal

from pydantic import TypeAdapter

from quantcore.domain.ohlcv import UTCTimestamp
from quantcore.quantitative.contracts import (
    MetricParameters,
    MetricResult,
    ResultQuality,
    Sample,
    SeriesId,
)
from quantcore.quantitative.metrics import calculate, get_metric

_TIMESTAMP = TypeAdapter[datetime](UTCTimestamp)
type _Row = tuple[Sample, ...]
type Update = tuple[Sample, Sample | None, datetime]


class RollingWindow:
    """Keep at most window_size rows. Replay earlier event positions in a fresh instance."""

    def __init__(
        self, metric: str, series: tuple[SeriesId, ...], parameters: MetricParameters
    ) -> None:
        self._metric = get_metric(metric)
        self._series = series
        self._parameters = parameters
        if len(series) != 1 + self._metric.requires_other:
            raise ValueError("incorrect number of input series")
        if self._metric.requires_percentile != (parameters.percentile is not None):
            raise ValueError("percentile parameter does not match metric")
        if parameters.min_samples < self._metric.min_samples:
            raise ValueError("minimum sample count is below the formula requirement")
        self._span = parameters.step * parameters.window_size
        self._rows: deque[_Row] = deque(maxlen=parameters.window_size)
        self._first_visible_end: datetime | None = None
        self._cutoff: datetime | None = None
        unit = series[0].unit
        self._unit = {
            "same": unit,
            "squared": f"({unit})^2",
            "product": f"({unit})*({series[-1].unit})",
            "dimensionless": "1",
        }[self._metric.unit_rule]

    def advance(
        self, sample: Sample, *, as_of: datetime, other: Sample | None = None
    ) -> MetricResult:
        cutoff = _TIMESTAMP.validate_python(as_of)
        end = sample.end_at
        if end > cutoff:
            raise ValueError("window end follows evaluation cutoff")
        if self._cutoff is not None and cutoff < self._cutoff:
            raise ValueError("evaluation cutoff cannot move backwards")
        if self._metric.requires_other != (other is not None):
            raise ValueError("second sample does not match metric")
        if other is not None and other.end_at != end:
            raise ValueError("paired samples must have the same interval end")
        start = end - self._span
        current: _Row = (sample,) if other is None else (sample, other)
        if self._rows:
            previous = self._rows[-1]
            elapsed = end - previous[0].end_at
            if elapsed.days < 0 or elapsed % self._parameters.step:
                raise ValueError("samples must follow event order and the configured interval")
            if not elapsed and previous != current:
                raise ValueError("conflicting duplicate interval")
        if not self._rows or self._rows[-1] != current:
            while self._rows and self._rows[0][0].end_at <= start:
                self._rows.popleft()
            self._rows.append(current)
        self._cutoff = cutoff

        visible = [sample for row in self._rows for sample in row if sample.available_at <= cutoff]
        ready = [row for row in self._rows if all(sample.available_at <= cutoff for sample in row)]
        if ready:
            first = ready[0][0].end_at
            self._first_visible_end = min(first, self._first_visible_end or first)

        expected_since_start = min(
            self._parameters.window_size,
            (end - (self._first_visible_end or end)) // self._parameters.step + 1,
        )
        values_by_row = [
            tuple(sample.value for sample in row if sample.value is not None) for row in ready
        ]
        valid = [row for row in values_by_row if len(row) == len(self._series)]
        quality: ResultQuality = "valid"
        value: Decimal | None = None
        if any(sample.quality == "conflict" for sample in visible):
            quality = "conflict"
        elif not ready or ready[-1][0].end_at != end:
            quality = "unavailable"
        elif len(ready) < expected_since_start or any(
            sample.quality == "gap" for sample in visible
        ):
            quality = "gap"
        elif len(valid) < len(ready):
            quality = "insufficient"
        elif len(valid) < self._parameters.min_samples:
            quality = "warm_up"
        else:
            values = tuple(row[0] for row in valid)
            secondary = tuple(row[1] for row in valid) if other is not None else None
            try:
                value = calculate(
                    self._metric.id, values, other=secondary, percentile=self._parameters.percentile
                )
            except ValueError:
                quality = "domain"
        return MetricResult(
            metric_id=self._metric.id,
            metric_version=self._metric.version,
            series=self._series,
            window_start=start,
            window_end=end,
            as_of=cutoff,
            available_at=max(sample.available_at for sample in visible)
            if value is not None
            else None,
            parameters=self._parameters,
            quality=quality,
            value=value,
            unit=self._unit,
            expected_count=self._parameters.window_size,
            valid_count=len(valid),
            references=tuple(dict.fromkeys(sample.reference for sample in visible)),
        )


def evaluate_batch(
    metric: str,
    series: tuple[SeriesId, ...],
    parameters: MetricParameters,
    updates: Iterable[Update],
) -> Iterator[MetricResult]:
    """Evaluate the same ordered updates and cutoffs as the incremental interface."""
    window = RollingWindow(metric, series, parameters)
    for sample, other, as_of in updates:
        yield window.advance(sample, as_of=as_of, other=other)
