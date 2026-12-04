"""Bounded causal snapshots of selected v1 rolling statistics."""

import hashlib
import json
from collections import OrderedDict
from collections.abc import Iterable
from datetime import datetime
from itertools import islice
from typing import Literal, Self

from pydantic import BaseModel, ConfigDict, TypeAdapter, model_validator

from quantcore.domain.ohlcv import UTCTimestamp
from quantcore.quantitative.contracts import MetricParameters, MetricResult, Sample, SeriesId
from quantcore.quantitative.feature_normalization import NORMALIZATIONS, calculate_normalization
from quantcore.quantitative.feature_registry import FEATURE_REGISTRY, FeatureDefinition, FeatureKey
from quantcore.quantitative.metrics import MetricSpec, get_metric
from quantcore.quantitative.rolling import RollingWindow

_STAMP = TypeAdapter[datetime](UTCTimestamp)


class FeatureSnapshot(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid", strict=True)

    version: Literal["1"] = "1"
    identity: str
    series: SeriesId
    as_of: UTCTimestamp
    window_end: UTCTimestamp
    features: tuple[MetricResult, ...]

    @model_validator(mode="after")
    def consistent(self) -> Self:
        if not self.features or any(
            feature.as_of != self.as_of
            or feature.window_end != self.window_end
            or feature.series != (self.series,)
            for feature in self.features
        ):
            raise ValueError("snapshot features must share identity, end and cutoff")
        return self


def _hash(value: object) -> str:
    return hashlib.sha256(
        json.dumps(value, sort_keys=True, separators=(",", ":")).encode()
    ).hexdigest()


def _feature_key(spec: MetricSpec) -> FeatureKey:
    source = "normalizations" if spec.id in NORMALIZATIONS else "statistics"
    return f"{source}.{spec.id}", spec.version


def _missing_end(
    spec: MetricSpec,
    series: SeriesId,
    parameters: MetricParameters,
    samples: tuple[Sample, ...],
    *,
    start: datetime,
    end: datetime,
    cutoff: datetime,
) -> MetricResult:
    unit = {
        "same": series.unit,
        "squared": f"({series.unit})^2",
        "dimensionless": "1",
    }[spec.unit_rule]
    return MetricResult(
        metric_id=spec.id,
        metric_version=spec.version,
        series=(series,),
        window_start=start,
        window_end=end,
        as_of=cutoff,
        available_at=None,
        parameters=parameters,
        quality="conflict"
        if any(sample.quality == "conflict" for sample in samples)
        else "unavailable",
        value=None,
        unit=unit,
        expected_count=parameters.window_size,
        valid_count=sum(sample.quality == "valid" for sample in samples),
        references=tuple(dict.fromkeys(sample.reference for sample in samples)),
    )


class FeatureEngine:
    """Cache only complete requests; callers supply all revisions visible at each cutoff.

    This interface consumes observed data only. Supplying an incomplete revision
    set can hide conflicts and is never a qualified point-in-time read. To
    distinguish a leading gap from early history, include the latest preceding
    endpoint, if any. A missing terminal endpoint is unavailable at the cutoff.
    Executable definitions are unary statistics and normalizations on one cadence.
    """

    def __init__(self, *, cache_capacity: int = 128) -> None:
        if type(cache_capacity) is not int or cache_capacity < 0:
            raise ValueError("cache capacity must be a nonnegative integer")
        self._capacity = cache_capacity
        self._cache: OrderedDict[str, FeatureSnapshot] = OrderedDict()

    def snapshot(
        self,
        *,
        series: SeriesId,
        samples: Iterable[Sample],
        as_of: datetime,
        window_end: datetime,
        parameters: MetricParameters,
        metrics: tuple[str, ...],
        complete_revision_set: bool,
    ) -> FeatureSnapshot:
        cutoff, end = _STAMP.validate_python(as_of), _STAMP.validate_python(window_end)
        if complete_revision_set is not True:
            raise ValueError("a complete revision set is required")
        if not metrics or len(set(metrics)) != len(metrics):
            raise ValueError("feature selection must be nonempty and unique")
        if end > cutoff:
            raise ValueError("window end exceeds cutoff")
        specs = tuple(
            NORMALIZATIONS[metric] if metric in NORMALIZATIONS else get_metric(metric)
            for metric in metrics
        )
        if parameters.percentile is not None and not any(
            spec.requires_percentile for spec in specs
        ):
            raise ValueError("percentile parameter does not match selected metrics")
        if any(spec.requires_other for spec in specs):
            raise ValueError("selected feature requires a second input series")
        start = end - parameters.step * parameters.window_size
        available = sorted(
            (
                sample
                for sample in samples
                if sample.end_at <= end and sample.available_at <= cutoff
            ),
            key=lambda item: (
                item.end_at,
                item.available_at,
                item.reference,
                item.model_dump_json(),
            ),
        )
        previous = max(
            (sample.end_at for sample in available if sample.end_at <= start), default=None
        )
        visible = [
            sample for sample in available if sample.end_at > start or sample.end_at == previous
        ]
        grouped: dict[datetime, list[Sample]] = {}
        for item in visible:
            grouped.setdefault(item.end_at, []).append(item)
        resolved: list[Sample] = []
        for endpoint, variants in grouped.items():
            fingerprints = {(item.value, item.quality) for item in variants}
            if len(fingerprints) > 1 or any(item.quality == "conflict" for item in variants):
                resolved.append(
                    Sample(
                        end_at=endpoint,
                        available_at=max(x.available_at for x in variants),
                        value=None,
                        quality="conflict",
                        reference="conflict:"
                        + _hash([x.model_dump(mode="json") for x in variants]),
                    )
                )
            else:
                resolved.append(variants[0])
        request = {
            "version": "1",
            "series": series.model_dump(mode="json"),
            "as_of": cutoff.isoformat(),
            "window_end": end.isoformat(),
            "parameters": parameters.model_dump(mode="json"),
            "metrics": [(spec.id, spec.version) for spec in specs],
            "visible": [item.model_dump(mode="json") for item in visible],
        }
        key = _hash(request)
        if key in self._cache:
            self._cache.move_to_end(key)
            return self._cache[key]
        window_samples = tuple(sample for sample in resolved if sample.end_at > start)
        if any((end - sample.end_at) % parameters.step for sample in resolved):
            raise ValueError("samples must follow the configured interval")

        def compute(
            definition: FeatureDefinition, upstream: tuple[MetricResult, ...]
        ) -> MetricResult:
            metric = definition.id.split(".", 1)[1]
            normalization = definition.source == "normalizations"
            spec = NORMALIZATIONS[metric] if normalization else get_metric(metric)
            if spec.version != definition.version:
                raise ValueError("selected metric version differs from the native implementation")
            if parameters.min_samples < spec.min_samples:
                raise ValueError("minimum sample count is below the formula requirement")
            if normalization:
                (base,) = upstream
                value = base.value
                quality = base.quality
                if quality == "valid" and metric != "normalization_zscore":
                    try:
                        value = calculate_normalization(
                            metric,
                            tuple(
                                sample.value
                                for sample in window_samples
                                if sample.value is not None
                            ),
                        )
                    except ValueError:
                        quality, value = "domain", None
                return MetricResult.model_validate(
                    {
                        **base.model_dump(),
                        "metric_id": metric,
                        "metric_version": spec.version,
                        "unit": "1",
                        "value": value,
                        "quality": quality,
                        "available_at": base.available_at if value is not None else None,
                    }
                )
            effective_parameters = parameters
            if not spec.requires_percentile and parameters.percentile is not None:
                effective_parameters = parameters.model_copy(update={"percentile": None})
            rolling = RollingWindow(metric, (series,), effective_parameters)
            if not window_samples or window_samples[-1].end_at != end:
                return _missing_end(
                    spec,
                    series,
                    effective_parameters,
                    window_samples,
                    start=start,
                    end=end,
                    cutoff=cutoff,
                )
            for sample in resolved:
                result = rolling.advance(sample, as_of=cutoff)
            return result

        selected = tuple(_feature_key(spec) for spec in specs)
        outputs = FEATURE_REGISTRY.evaluate(selected, compute)
        snapshot = FeatureSnapshot(
            identity=key, series=series, as_of=cutoff, window_end=end, features=outputs
        )
        if self._capacity:
            self._cache[key] = snapshot
            if len(self._cache) > self._capacity:
                self._cache.popitem(last=False)
        return snapshot


class IncrementalFeatureEngine:
    """Replay complete commit groups with monotonic cutoffs and window ends.

    The caller attests that each group covers all observations after the prior
    cutoff through the new cutoff. An empty group can query another endpoint
    at an already admitted cutoff. Replaying earlier endpoints requires a fresh
    engine or the batch interface. The cap bounds both incoming groups and the
    retained data, including the preceding endpoint and pending future windows.
    """

    def __init__(
        self,
        *,
        series: SeriesId,
        parameters: MetricParameters,
        metrics: tuple[str, ...],
        max_observations: int = 4096,
    ) -> None:
        if type(max_observations) is not int or max_observations < 1:
            raise ValueError("max_observations must be positive")
        self._series, self._parameters, self._metrics = series, parameters, metrics
        self._limit = max_observations
        self._samples: tuple[Sample, ...] = ()
        self._cutoff: datetime | None = None
        self._window_end: datetime | None = None
        self._engine = FeatureEngine()

    def advance(
        self,
        samples: Iterable[Sample],
        *,
        as_of: datetime,
        window_end: datetime,
        complete_revision_set: bool,
    ) -> FeatureSnapshot:
        cutoff, end = _STAMP.validate_python(as_of), _STAMP.validate_python(window_end)
        if complete_revision_set is not True:
            raise ValueError("a complete revision set is required")
        if self._cutoff is not None and cutoff < self._cutoff:
            raise ValueError("cutoff cannot move backwards")
        if self._window_end is not None and end < self._window_end:
            raise ValueError("window end cannot move backwards")
        incoming = tuple(islice(samples, self._limit + 1))
        if len(incoming) > self._limit:
            raise ValueError("observation capacity exceeded")
        if any(sample.available_at > cutoff for sample in incoming):
            raise ValueError("observation is not yet available")
        if self._cutoff is not None and any(
            sample.available_at <= self._cutoff for sample in incoming
        ):
            raise ValueError("observation belongs to an already closed cutoff")
        start = end - self._parameters.step * self._parameters.window_size
        candidate = (*self._samples, *incoming)
        preceding = max((row.end_at for row in candidate if row.end_at <= start), default=None)
        retained = tuple(row for row in candidate if preceding is None or row.end_at >= preceding)
        if len(retained) > self._limit:
            raise ValueError("observation capacity exceeded")
        result = self._engine.snapshot(
            series=self._series,
            samples=retained,
            as_of=cutoff,
            window_end=end,
            parameters=self._parameters,
            metrics=self._metrics,
            complete_revision_set=complete_revision_set,
        )
        self._samples = retained
        self._cutoff = cutoff
        self._window_end = end
        return result
