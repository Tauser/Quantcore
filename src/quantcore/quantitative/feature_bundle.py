"""Compose already calculated features for one instrument at a common cutoff."""

import hashlib
import json
from collections.abc import Iterable
from dataclasses import dataclass
from datetime import datetime
from typing import Annotated, Literal, Self

from pydantic import BaseModel, ConfigDict, Field, TypeAdapter, field_validator, model_validator

from quantcore.domain.futures import PerpetualInstrument
from quantcore.domain.ohlcv import UTCTimestamp
from quantcore.quantitative.contracts import MetricResult, SeriesId
from quantcore.quantitative.feature_derivative_result import (
    DerivativeFeatureResult,
    ResearchDerivativeFeatureResult,
)
from quantcore.quantitative.feature_engine import FeatureSnapshot
from quantcore.quantitative.feature_timeframes import Timeframe, _step, candle_window
from quantcore.quantitative.indicators import IndicatorResult

_TIMESTAMP = TypeAdapter[datetime](UTCTimestamp)
type _Feature = (
    MetricResult | IndicatorResult | DerivativeFeatureResult | ResearchDerivativeFeatureResult
)


class DerivativeReceiptReference(BaseModel):
    """Identity for independent replay against a USD-M witness store."""

    model_config = ConfigDict(
        frozen=True, extra="forbid", strict=True, revalidate_instances="always"
    )
    witness_sha256: Annotated[str, Field(pattern=r"^[0-9a-f]{64}$")]
    eligibility: Literal["research_only"] = "research_only"


class FeatureBundleEntry(BaseModel):
    """Compose one snapshot, indicator or native derivative result."""

    model_config = ConfigDict(frozen=True, extra="forbid", strict=True)
    timeframe: Timeframe | None
    receipt: DerivativeReceiptReference | None = Field(
        default=None, exclude_if=lambda value: value is None
    )
    result: (
        FeatureSnapshot
        | IndicatorResult
        | DerivativeFeatureResult
        | ResearchDerivativeFeatureResult
    )

    @model_validator(mode="after")
    def consistent_timeframe(self) -> Self:
        if isinstance(self.result, (DerivativeFeatureResult, ResearchDerivativeFeatureResult)):
            if self.timeframe is not None:
                raise ValueError("derivatives bundle entries require an absent timeframe")
            if isinstance(self.result, ResearchDerivativeFeatureResult) and self.receipt is None:
                raise ValueError("research derivatives bundle entries require a witness receipt")
        elif self.receipt is not None:
            raise ValueError("only derivatives entries can reference a USD-M witness")
        elif self.timeframe is None:
            raise ValueError("windowed bundle entries require a timeframe")
        return self

    @property
    def features(self) -> tuple[_Feature, ...]:
        return self.result.features if isinstance(self.result, FeatureSnapshot) else (self.result,)


@dataclass(frozen=True, slots=True)
class FeatureBundleReference:
    series: SeriesId
    timeframe: Timeframe | None
    reference: str


def _scope(series: SeriesId) -> tuple[str, str, str]:
    return series.venue, series.market, series.instrument


def _encoded(value: object) -> str:
    return json.dumps(value, sort_keys=True, separators=(",", ":"))


def _entry_key(entry: FeatureBundleEntry) -> str:
    return _encoded(entry.model_dump(mode="json"))


def _canonical_entries(entries: Iterable[FeatureBundleEntry]) -> tuple[FeatureBundleEntry, ...]:
    # Model instances can contain updates that bypassed their original validation.
    validated = (FeatureBundleEntry.model_validate(entry.model_dump()) for entry in entries)
    return tuple(sorted(validated, key=_entry_key))


def _identity(as_of: datetime, entries: tuple[FeatureBundleEntry, ...]) -> str:
    payload = {
        "version": "1",
        "as_of": as_of.isoformat(),
        "entries": list(map(_entry_key, entries)),
    }
    return hashlib.sha256(_encoded(payload).encode()).hexdigest()


def _feature_key(feature: _Feature, entry: FeatureBundleEntry) -> tuple[object, ...]:
    if isinstance(feature, (DerivativeFeatureResult, ResearchDerivativeFeatureResult)):
        return (
            "derivative",
            feature.metric_id,
            feature.metric_version,
            feature.series,
            feature.percentile,
            feature.window_start,
            feature.window_end,
        )
    common = (entry.result.series, entry.timeframe, feature.window_start, feature.window_end)
    if isinstance(feature, MetricResult):
        return ("metric", feature.metric_id, feature.metric_version, feature.parameters, *common)
    return (
        "indicator",
        feature.indicator_id,
        feature.version,
        tuple(sorted(feature.parameters)),
        *common,
    )


class FeatureBundle(BaseModel):
    """Validate declared composition metadata for already calculated features.

    The bundle checks declared cuts, availability and shared instrument identity.
    It cannot establish receipt, source completeness or upstream calculation
    eligibility. Indicator results do not carry cadence, so their timeframe is
    supplied by the caller and the same result cannot carry multiple labels.
    Fixed-step metric results must follow the timeframe's UTC calendar.
    Calendar-month metric windows are unsupported. Native derivatives use no
    candle timeframe. Sampled liquidation results retain their observed windows.
    """

    model_config = ConfigDict(frozen=True, extra="forbid", strict=True)
    version: Literal["1"] = "1"
    identity: str
    as_of: UTCTimestamp
    entries: Annotated[tuple[FeatureBundleEntry, ...], Field(min_length=1)]

    @classmethod
    def build(cls, *, as_of: datetime, entries: Iterable[FeatureBundleEntry]) -> Self:
        cutoff = _TIMESTAMP.validate_python(as_of)
        ordered = _canonical_entries(entries)
        return cls(identity=_identity(cutoff, ordered), as_of=cutoff, entries=ordered)

    @field_validator("entries")
    @classmethod
    def canonicalize_entries(
        cls, entries: tuple[FeatureBundleEntry, ...]
    ) -> tuple[FeatureBundleEntry, ...]:
        return _canonical_entries(entries)

    @model_validator(mode="after")
    def consistent(self) -> Self:
        scope = _scope(self.entries[0].result.series)
        snapshots: set[str] = set()
        indicator_timeframes: dict[IndicatorResult, Timeframe] = {}
        derivative_instrument: PerpetualInstrument | None = None
        features: set[tuple[object, ...]] = set()
        for entry in self.entries:
            result = entry.result
            timeframe = entry.timeframe
            if _scope(result.series) != scope:
                raise ValueError("bundle entries must share the venue, market and instrument")
            if result.as_of != self.as_of:
                raise ValueError("bundle entries must use the same cutoff")
            if isinstance(result, (DerivativeFeatureResult, ResearchDerivativeFeatureResult)):
                if result.available_at is not None and result.available_at > self.as_of:
                    raise ValueError("derivatives bundle entry availability exceeds the cutoff")
                if derivative_instrument is not None and result.instrument != derivative_instrument:
                    raise ValueError(
                        "derivatives bundle entries require matching instrument metadata"
                    )
                derivative_instrument = result.instrument
            elif result.window_end > self.as_of:
                raise ValueError("bundle entries must end by the cutoff")

            if isinstance(result, FeatureSnapshot):
                if not result.identity.strip() or not result.features:
                    raise ValueError("bundle snapshots require an identity and feature results")
                if result.identity in snapshots:
                    raise ValueError("duplicate feature snapshot identity")
                snapshots.add(result.identity)
                if timeframe == "1M":
                    raise ValueError(
                        "fixed-step metric snapshots cannot declare a calendar-month timeframe"
                    )
            elif isinstance(result, IndicatorResult):
                assert timeframe is not None
                if not result.indicator_id.strip() or not result.version.strip():
                    raise ValueError("bundle indicators require an ID and version")
                if len({name for name, _ in result.parameters}) != len(result.parameters):
                    raise ValueError("duplicate indicator parameter")
                if len({value.component for value in result.values}) != len(result.values):
                    raise ValueError("duplicate indicator component")
                if indicator_timeframes.setdefault(result, timeframe) != timeframe:
                    raise ValueError("the same indicator result has conflicting timeframe labels")

            for feature in entry.features:
                if not isinstance(
                    feature, (DerivativeFeatureResult, ResearchDerivativeFeatureResult)
                ) and (
                    feature.as_of != self.as_of
                    or feature.window_end != result.window_end
                    or feature.window_start >= feature.window_end
                    or (feature.available_at is not None and feature.available_at > self.as_of)
                ):
                    raise ValueError("bundle features must share the entry window and cutoff")
                if isinstance(feature, MetricResult):
                    assert timeframe is not None
                    if feature.series != (result.series,):
                        raise ValueError("metric does not match its bundle entry series")
                    if feature.parameters.step != _step(timeframe):
                        raise ValueError("metric cadence does not match its bundle timeframe")
                    window = candle_window(timeframe, feature.window_start)
                    if window.open_at != feature.window_start:
                        raise ValueError(
                            "metric window does not follow its timeframe's UTC calendar"
                        )
                if any(not reference.strip() for reference in feature.references):
                    raise ValueError("bundle features require nonblank evidence references")
                key = _feature_key(feature, entry)
                if key in features:
                    raise ValueError("duplicate bundle feature")
                features.add(key)

        if self.identity != _identity(self.as_of, self.entries):
            raise ValueError("bundle identity does not match its contents")
        return self

    @property
    def references(self) -> tuple[FeatureBundleReference, ...]:
        """Return distinct evidence references scoped to their series and timeframe."""
        records = {
            FeatureBundleReference(entry.result.series, entry.timeframe, reference)
            for entry in self.entries
            for feature in entry.features
            for reference in feature.references
        }
        return tuple(
            sorted(
                records,
                key=lambda item: (
                    item.series.model_dump_json(),
                    item.timeframe or "",
                    item.reference,
                ),
            )
        )
