"""Point-in-time selection for the native technical indicator evaluator."""

from collections.abc import Iterable, Mapping
from datetime import datetime, timedelta
from decimal import Decimal

from pydantic import TypeAdapter

from quantcore.domain.futures import PerpetualInstrument
from quantcore.domain.microstructure import MicroInstrument
from quantcore.domain.ohlcv import UTCTimestamp
from quantcore.quantitative.contracts import SeriesId
from quantcore.quantitative.indicator_types import IndicatorBar, Parameter
from quantcore.quantitative.indicators import REGISTRY, IndicatorResult, IndicatorWindow

_TIMESTAMP = TypeAdapter[datetime](UTCTimestamp)


def _ohlcv(bar: IndicatorBar) -> tuple[Decimal | None, ...]:
    return bar.open, bar.high, bar.low, bar.close, bar.base_volume, bar.quote_volume


def evaluate_indicator_as_of(
    indicator: str,
    series: SeriesId,
    step: timedelta,
    bars: Iterable[IndicatorBar],
    *,
    window_start: datetime,
    window_end: datetime,
    as_of: datetime,
    complete_revision_set: bool,
    parameters: Mapping[str, Parameter] | None = None,
    max_bars: int = 4096,
    base_unit: str | None = None,
    instrument: PerpetualInstrument | MicroInstrument | None = None,
) -> IndicatorResult:
    """Evaluate qualified closed bars for one series in the requested segment.

    The caller supplies bars from the stated series and attests that all variants
    durably visible at the cutoff are present. The explicit start controls seeds
    for recursive indicators. Native evaluation determines the effective start
    after gaps and enforces the contiguous history limit. Each call replays the
    selected segment, including after revisions, without retaining state.
    """
    if complete_revision_set is not True:
        raise ValueError("a complete revision set is required")
    if base_unit is not None and (
        instrument is None
        or (instrument.venue, instrument.market, instrument.symbol, instrument.quote_asset)
        != (series.venue, series.market, series.instrument, series.unit)
        or base_unit != instrument.base_asset
    ):
        raise ValueError("base unit requires matching instrument metadata")
    component_parameters = dict(parameters) if parameters is not None else None
    window = IndicatorWindow(
        indicator,
        series,
        step,
        parameters=component_parameters,
        max_bars=max_bars,
        base_unit=base_unit,
    )
    start, end, cutoff = (
        _TIMESTAMP.validate_python(stamp) for stamp in (window_start, window_end, as_of)
    )
    if not start < end <= cutoff or (end - start) % step:
        raise ValueError("window must follow the configured cadence and end by the cutoff")

    visible = sorted(
        (bar for bar in bars if start < bar.end_at <= end and bar.available_at <= cutoff),
        key=lambda bar: (bar.end_at, bar.available_at, bar.reference, bar.model_dump_json()),
    )
    if any(bar.end_at - bar.open_at != step or (end - bar.end_at) % step for bar in visible):
        raise ValueError("visible bars must follow the configured cadence")

    slots: dict[datetime, list[IndicatorBar]] = {}
    for bar in visible:
        slots.setdefault(bar.end_at, []).append(bar)
    endpoint = end
    while endpoint in slots:
        endpoint -= step
    suffix = [bar for bar in visible if bar.end_at > endpoint]
    resolved: dict[datetime, IndicatorBar] = {}
    prior = [bar for bar in visible if bar.end_at <= endpoint]
    if prior:
        predecessor = max(prior, key=lambda bar: bar.end_at)
        resolved[predecessor.end_at] = predecessor
    conflict = False
    for bar in suffix:
        first = resolved.setdefault(bar.end_at, bar)
        if bar is not first and _ohlcv(bar) != _ohlcv(first):
            conflict = True

    if conflict or end not in resolved:
        spec = REGISTRY[indicator]
        effective = {**spec.defaults, **(component_parameters or {})}
        return IndicatorResult(
            indicator_id=indicator,
            version=spec.version,
            series=series,
            parameters=tuple(sorted((name, str(value)) for name, value in effective.items())),
            window_start=start,
            window_end=end,
            as_of=cutoff,
            available_at=None,
            quality="conflict" if conflict else "unavailable",
            values=(),
            references=tuple(dict.fromkeys(bar.reference for bar in suffix)) if conflict else (),
        )

    for bar in resolved.values():
        result = window.advance(bar, as_of=cutoff)
    return result
