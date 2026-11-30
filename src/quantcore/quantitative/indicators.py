"""Versioned technical indicators over qualified candles."""

from collections.abc import Iterable, Iterator, Mapping
from datetime import datetime, timedelta
from decimal import ROUND_HALF_EVEN, Context, Decimal, localcontext
from types import MappingProxyType
from typing import Self

from pydantic import BaseModel, ConfigDict, TypeAdapter, model_validator

from quantcore.domain.ohlcv import ExactDecimal, UTCTimestamp
from quantcore.quantitative import (
    indicator_averages,
    indicator_momentum,
    indicator_trend,
    indicator_volatility,
    indicator_volume,
)
from quantcore.quantitative.contracts import ResultQuality, SeriesId
from quantcore.quantitative.indicator_types import (
    IndicatorBar,
    IndicatorDefinition,
    MissingInput,
    Parameter,
    WarmUp,
)
from quantcore.quantitative.metrics import PRECISION

_FAMILIES = (
    indicator_averages,
    indicator_momentum,
    indicator_trend,
    indicator_volatility,
    indicator_volume,
)
_COMPUTE = {name: family.compute for family in _FAMILIES for name in family.DEFINITIONS}
REGISTRY: Mapping[str, IndicatorDefinition] = MappingProxyType(
    {name: definition for family in _FAMILIES for name, definition in family.DEFINITIONS.items()}
)
_TIMESTAMP = TypeAdapter[datetime](UTCTimestamp)
_CONTEXT = Context(prec=PRECISION, rounding=ROUND_HALF_EVEN)


class IndicatorValue(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid", strict=True)

    component: str
    value: ExactDecimal
    unit: str


class IndicatorResult(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid", strict=True)

    indicator_id: str
    version: str
    series: SeriesId
    parameters: tuple[tuple[str, str], ...]
    window_start: UTCTimestamp
    window_end: UTCTimestamp
    as_of: UTCTimestamp
    available_at: UTCTimestamp | None
    quality: ResultQuality
    values: tuple[IndicatorValue, ...]
    references: tuple[str, ...]

    @model_validator(mode="after")
    def validate_result(self) -> Self:
        if not self.window_start < self.window_end <= self.as_of:
            raise ValueError("indicator window must end by the cutoff")
        if self.quality == "valid":
            if (
                self.available_at is None
                or not self.window_end <= self.available_at <= self.as_of
                or not self.values
                or not self.references
            ):
                raise ValueError("valid indicator requires timely values and evidence")
        elif self.available_at is not None or self.values:
            raise ValueError("invalid indicator must have no values or effective availability")
        return self


def _parameters(
    definition: IndicatorDefinition, overrides: Mapping[str, Parameter] | None
) -> dict[str, Parameter]:
    parameters = dict(definition.defaults)
    for key, value in (overrides or {}).items():
        if key not in parameters:
            raise ValueError(f"unknown indicator parameter: {key}")
        if type(value) is not type(parameters[key]):
            raise ValueError(f"incorrect type for indicator parameter: {key}")
        if isinstance(value, Decimal) and (
            not value.is_finite()
            or len(value.as_tuple().digits) > 256
            or (value and abs(value.adjusted()) > 4096)
        ):
            raise ValueError(f"indicator parameter outside the numeric domain: {key}")
        if (
            isinstance(value, int)
            and key not in ("approximate", "anchor_epoch_seconds")
            and value < 1
        ):
            raise ValueError(f"indicator period must be positive: {key}")
        parameters[key] = value
    return parameters


class IndicatorWindow:
    """Evaluate ordered updates from a complete, qualified segment."""

    def __init__(
        self,
        indicator: str,
        series: SeriesId,
        step: timedelta,
        *,
        parameters: Mapping[str, Parameter] | None = None,
        max_bars: int = 4096,
        base_unit: str | None = None,
    ) -> None:
        if step <= timedelta(0) or type(max_bars) is not int or max_bars < 1:
            raise ValueError("positive cadence and history capacity are required")
        self._name = indicator
        self._spec = REGISTRY[indicator]
        self._parameters = _parameters(self._spec, parameters)
        if "fast" in self._parameters and self._parameters["fast"] >= self._parameters["slow"]:
            raise ValueError("indicator requires fast < slow")
        if indicator == "anchored_vwap" and (
            parameters is None or "anchor_epoch_seconds" not in parameters
        ):
            raise ValueError("anchored VWAP requires an explicit UTC anchor")
        if "periods_per_year" in self._parameters and (
            parameters is None or "periods_per_year" not in parameters
        ):
            raise ValueError("annualized volatility requires explicit periods_per_year")
        if "base" in self._spec.outputs.values() and (base_unit is None or not base_unit.strip()):
            raise ValueError("indicator requires a base volume unit")
        self._units = {
            "price": series.unit,
            "base": base_unit or "",
            "percent": "%",
            "ratio": "1",
            "direction": "1",
        }
        self._series = series
        self._step = step
        self._max_bars = max_bars
        self._bars: list[IndicatorBar] = []
        self._cutoff: datetime | None = None
        self._gap = False

    def advance(self, bar: IndicatorBar, *, as_of: datetime) -> IndicatorResult:
        cutoff = _TIMESTAMP.validate_python(as_of)
        if bar.end_at > cutoff:
            raise ValueError("indicator candle closes after the cutoff")
        if self._cutoff is not None and cutoff < self._cutoff:
            raise ValueError("indicator cutoff cannot move backwards")
        if bar.end_at - bar.open_at != self._step:
            raise ValueError("indicator candle duration differs from the series cadence")
        if bar.available_at > cutoff:
            self._cutoff = cutoff
            return self._result((bar,), cutoff, "unavailable")

        previous = self._bars[-1] if self._bars else None
        if previous is not None and previous != bar:
            gap = bar.open_at - previous.end_at
            if gap < timedelta(0) or gap % self._step:
                raise ValueError(
                    "out-of-order candle, revision or misaligned cadence; replay required"
                )
            if gap:
                self._bars.clear()
            elif len(self._bars) == self._max_bars:
                raise ValueError("indicator history capacity exceeded; select an explicit segment")
            self._gap = bool(gap)
        if previous != bar:
            self._bars.append(bar)
        self._cutoff = cutoff
        history = tuple(self._bars)
        if self._gap:
            return self._result(history, cutoff, "gap")
        with localcontext(_CONTEXT):
            try:
                values = _COMPUTE[self._name](self._name, history, self._parameters)
            except WarmUp:
                return self._result(history, cutoff, "warm_up")
            except MissingInput:
                return self._result(history, cutoff, "insufficient")
            except ValueError:
                return self._result(history, cutoff, "domain")
        return self._result(history, cutoff, "valid", values)

    def _result(
        self,
        bars: tuple[IndicatorBar, ...],
        cutoff: datetime,
        quality: ResultQuality,
        values: Mapping[str, Decimal] | None = None,
    ) -> IndicatorResult:
        return IndicatorResult(
            indicator_id=self._name,
            version=self._spec.version,
            series=self._series,
            parameters=tuple(
                sorted((name, str(value)) for name, value in self._parameters.items())
            ),
            window_start=bars[0].open_at,
            window_end=bars[-1].end_at,
            as_of=cutoff,
            available_at=max(bar.available_at for bar in bars) if values else None,
            quality=quality,
            values=tuple(
                IndicatorValue(
                    component=name, value=value, unit=self._units[self._spec.outputs[name]]
                )
                for name, value in (values or {}).items()
            ),
            references=(
                tuple(dict.fromkeys(bar.reference for bar in bars))
                if quality != "unavailable"
                else ()
            ),
        )


def evaluate_indicators(
    indicator: str,
    series: SeriesId,
    step: timedelta,
    updates: Iterable[tuple[IndicatorBar, datetime]],
    *,
    parameters: Mapping[str, Parameter] | None = None,
    max_bars: int = 4096,
    base_unit: str | None = None,
) -> Iterator[IndicatorResult]:
    window = IndicatorWindow(
        indicator, series, step, parameters=parameters, max_bars=max_bars, base_unit=base_unit
    )
    for bar, cutoff in updates:
        yield window.advance(bar, as_of=cutoff)
