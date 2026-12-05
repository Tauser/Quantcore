"""Point-in-time windows of observed executions and sampled visible books (F3.2).

Two windows feed the flow and liquidity engines:

* ``FlowWindow`` splits one qualified trade selection into closed buckets of a fixed
  step. Only buckets that end by the cutoff and by the selection end are used, and a
  trade counts only if its receipt was committed by the cutoff. Empty buckets stay
  empty: nothing is imputed. Coverage is the selection's: gaps between observed trade
  IDs, conflicting deliveries and the RPI classification of the observed records.
* ``BookWindow`` samples the latest qualified book view visible at each step. A
  sample without a fresh, synchronized and uncrossed view is missing knowledge, and
  only the trailing contiguous run of samples is used, as in the F3.1 segment.

Both publish one ``EvidenceInput`` and their own references. The engine wrapper
``classify_windows`` applies the uniform abstention rules of the F3.1 contract.
"""

from collections.abc import Callable, Iterable, Sequence
from dataclasses import dataclass
from datetime import datetime, timedelta
from decimal import ROUND_HALF_EVEN, Context, Decimal, localcontext
from fractions import Fraction
from typing import Literal, Protocol

from pydantic import BaseModel, TypeAdapter

from quantcore.domain.microstructure import (
    AggregateTrade,
    MicroInstrument,
    MicroObservation,
    Trade,
)
from quantcore.domain.ohlcv import UTCTimestamp
from quantcore.intelligence.engine import Finding, Method
from quantcore.intelligence.evidence import (
    UNKNOWN,
    EvidenceInput,
    EvidenceQuality,
    MarketEvidence,
    Measurement,
    Nature,
    expires,
    parameter_items,
)
from quantcore.quantitative.contracts import SeriesId
from quantcore.quantitative.indicator_types import MissingInput, WarmUp
from quantcore.quantitative.metrics import PRECISION, _decimal, _fraction
from quantcore.quantitative.orderflow_book import BookMetrics, DepthView, analyze_book
from quantcore.quantitative.orderflow_trades import TradeSelection

_STAMP = TypeAdapter[datetime](UTCTimestamp)
_CONTEXT = Context(prec=PRECISION, rounding=ROUND_HALF_EVEN)
_ZERO = Fraction(0)

#: One identity per execution population: trades and aggregate trades of the same
#: instrument describe the same executions and must never be counted together.
EXECUTIONS_SOURCE = "binance-executions"
BOOK_SOURCE = "binance-depth"
RESEARCH_ONLY_NOTE = "USD-M input is research_only (ADR 0008)"
#: Evidence validity of every F3.2 method, in steps; windows may not be staler.
VALIDITY_STEPS = 2


@dataclass(frozen=True, slots=True)
class FlowBucket:
    """Observed aggressive volume in ``[open_at, end_at)``; prices are None if empty."""

    open_at: datetime
    end_at: datetime
    available_at: datetime
    buy_base: Decimal
    sell_base: Decimal
    buy_quote: Decimal
    sell_quote: Decimal
    count: int
    first_price: Decimal | None
    high: Decimal | None
    low: Decimal | None
    last_price: Decimal | None

    @property
    def total_base(self) -> Decimal:
        return self.buy_base + self.sell_base

    @property
    def delta_base(self) -> Decimal:
        return self.buy_base - self.sell_base

    @property
    def total_quote(self) -> Decimal:
        return self.buy_quote + self.sell_quote


@dataclass(frozen=True, slots=True)
class FlowWindow:
    """Closed trade buckets visible at ``as_of`` with the selection coverage."""

    series: SeriesId
    step: timedelta
    as_of: datetime
    buckets: tuple[FlowBucket, ...]
    quality: EvidenceQuality
    note: str
    revision: str
    observed_records: int
    missing_ids: int
    conflicts: int
    rpi_coverage: Literal["unknown", "partial", "reported"]
    known_rpi_base: Decimal | None
    quote_unit: str

    @property
    def last_end(self) -> datetime:
        return self.buckets[-1].end_at

    def evidence_input(self) -> EvidenceInput:
        return EvidenceInput(
            series=self.series,
            step=self.step,
            window_start=self.buckets[0].open_at,
            window_end=self.buckets[-1].end_at,
            available_at=max(bucket.available_at for bucket in self.buckets),
            count=len(self.buckets),
        )

    def references(self) -> tuple[str, ...]:
        return (f"trades:{self.series.dataset}:{self.revision}",)

    def coverage_measurements(self) -> dict[str, tuple[Decimal, str]]:
        """Sample and RPI coverage published with every trade-based finding."""

        total = sum((bucket.total_base for bucket in self.buckets), Decimal(0))
        rpi_code = {"unknown": 0, "partial": 1, "reported": 2}[self.rpi_coverage]
        result = {
            "observed_records": (Decimal(self.observed_records), "count"),
            "missing_trade_ids": (Decimal(self.missing_ids), "count"),
            "rpi_coverage_code": (Decimal(rpi_code), "0=unknown,1=partial,2=reported"),
        }
        if self.known_rpi_base is not None and total:
            result["known_rpi_share"] = (self.known_rpi_base / total, "1")
        return result


def coverage_watermark(
    observations: Iterable[MicroObservation], *, instrument: MicroInstrument, as_of: datetime
) -> datetime | None:
    """Latest execution time of a qualified trade whose receipt is visible at ``as_of``.

    Trades are committed in event order by the collectors, so a visible trade at
    or after a bucket end shows that the bucket's own receipts had been committed.
    """

    cutoff = _STAMP.validate_python(as_of)
    latest = None
    for row in observations:
        provenance = row.provenance
        if (
            row.instrument == instrument
            and isinstance(row.data, (Trade, AggregateTrade))
            and provenance.quality == "qualified"
            and provenance.committed_at is not None
            and provenance.committed_at <= cutoff
            and provenance.event_at is not None
        ):
            latest = provenance.event_at if latest is None else max(latest, provenance.event_at)
    return latest


def flow_window(
    selection: TradeSelection,
    *,
    step: timedelta,
    watermark: datetime | None = None,
    max_missing_share: Decimal = Decimal(0),
    stale_after: int = 2,
) -> FlowWindow:
    """Bucket a selection; coverage problems become abstention qualities.

    ``max_missing_share`` bounds missing IDs over the ID span of the trades in the
    closed buckets; IDs before the first or after the last of them are unknowable
    from the selection. Coverage must reach the last bucket: ``watermark`` (see
    ``coverage_watermark``) must show a visible trade at or after its end; without a
    watermark, the weaker check is that the last bucket itself has a trade. Otherwise
    empty trailing buckets could be a stopped collector or receipts not yet committed,
    and the window is ``insufficient``.
    ``stale_after`` cannot exceed the evidence validity of the engines (2 steps).
    """

    if not isinstance(step, timedelta) or step <= timedelta(0):
        raise ValueError("flow step must be a positive timedelta")
    if not 0 <= max_missing_share < 1 or not 1 <= stale_after <= VALIDITY_STEPS:
        raise ValueError("missing share must be in [0, 1) and staleness in [1, validity]")
    instrument = selection.instrument
    series = SeriesId(
        venue=instrument.venue,
        market=instrument.market,
        instrument=instrument.symbol,
        source=EXECUTIONS_SOURCE,
        dataset=selection.feed,
        version=selection.version,
        unit=instrument.base_asset,
    )
    used_ids: list[int] = []
    latest_event: datetime | None = None
    limit = min(selection.end, selection.as_of)
    count = (limit - selection.start) // step if limit > selection.start else 0
    totals: list[list[Fraction]] = [[_ZERO] * 4 for _ in range(count)]
    counts = [0] * count
    prices: list[list[Fraction]] = [[] for _ in range(count)]
    available = [selection.start + (index + 1) * step for index in range(count)]
    for record in selection.records:
        index = (record.event_at - selection.start) // step
        if index >= count:
            continue
        used_ids.append(record.id)
        latest_event = (
            record.event_at if latest_event is None else max(latest_event, record.event_at)
        )
        size, price = _fraction(record.quantity), _fraction(record.price)
        offset = 0 if record.aggressor_side == "buy" else 1
        totals[index][offset] += size
        totals[index][offset + 2] += size * price
        counts[index] += 1
        prices[index].append(price)
        available[index] = max(available[index], record.available_at)
    buckets = tuple(
        FlowBucket(
            open_at=selection.start + index * step,
            end_at=selection.start + (index + 1) * step,
            available_at=available[index],
            buy_base=_decimal(totals[index][0]),
            sell_base=_decimal(totals[index][1]),
            buy_quote=_decimal(totals[index][2]),
            sell_quote=_decimal(totals[index][3]),
            count=counts[index],
            first_price=_decimal(prices[index][0]) if prices[index] else None,
            high=_decimal(max(prices[index])) if prices[index] else None,
            low=_decimal(min(prices[index])) if prices[index] else None,
            last_price=_decimal(prices[index][-1]) if prices[index] else None,
        )
        for index in range(count)
    )
    coverage = selection.coverage
    span = max(used_ids) - min(used_ids) + 1 if used_ids else 0
    missing = (
        span
        - len(used_ids)
        - sum(1 for item in coverage.conflicts if used_ids and min(used_ids) < item < max(used_ids))
    )
    reached = bool(buckets) and (
        (watermark is not None and watermark >= buckets[-1].end_at)
        or (watermark is None and latest_event is not None and latest_event >= buckets[-1].open_at)
    )
    quality: EvidenceQuality
    if not buckets:
        quality, note = "unavailable", "no closed bucket is visible at the cutoff"
    elif coverage.conflicts:
        quality, note = "insufficient", f"{len(coverage.conflicts)} conflicting trade IDs"
    elif span and Fraction(missing, span) > _fraction(max_missing_share):
        quality, note = "gap", f"{missing} trade IDs missing among {span}"
    elif not reached:
        quality, note = "insufficient", "coverage does not reach the last bucket end"
    elif selection.as_of >= buckets[-1].end_at + step * stale_after:
        quality, note = "stale", "the last closed bucket is stale at the cutoff"
    else:
        quality, note = "valid", ""
    return FlowWindow(
        series=series,
        step=step,
        as_of=selection.as_of,
        buckets=buckets,
        quality=quality,
        note=note,
        revision=selection.revision,
        observed_records=sum(counts),
        missing_ids=missing,
        conflicts=len(coverage.conflicts),
        rpi_coverage=coverage.rpi_coverage,
        known_rpi_base=coverage.known_rpi_base_volume,
        quote_unit=instrument.quote_asset,
    )


@dataclass(frozen=True, slots=True)
class BookSample:
    """Metrics of the latest qualified view known at ``at``."""

    at: datetime
    metrics: BookMetrics

    @property
    def top_depth(self) -> Decimal:
        return self.metrics.top_bid.base + self.metrics.top_ask.base


@dataclass(frozen=True, slots=True)
class BookWindow:
    series: SeriesId
    step: timedelta
    as_of: datetime
    samples: tuple[BookSample, ...]
    quality: EvidenceQuality
    note: str
    missing_samples: int

    @property
    def last_end(self) -> datetime:
        return self.samples[-1].at

    def evidence_input(self) -> EvidenceInput:
        return EvidenceInput(
            series=self.series,
            step=self.step,
            window_start=self.samples[0].at - self.step,
            window_end=self.samples[-1].at,
            available_at=self.samples[-1].at,
            count=len(self.samples),
        )

    def references(self) -> tuple[str, ...]:
        return tuple(
            dict.fromkeys(
                f"book:{sample.metrics.generation}:{sample.metrics.update_id}"
                for sample in self.samples
            )
        )


def book_window(
    views: Sequence[DepthView],
    *,
    start: datetime,
    step: timedelta,
    as_of: datetime,
    max_age: timedelta,
    required: int,
    top_n: int = 5,
    band_bps: Decimal = Decimal(10),
    stale_after: int = 2,
) -> BookWindow:
    """Sample at ``start + k * step`` (k >= 1) up to the cutoff.

    Each sample takes the view with the latest observation among those whose
    post-commit receipt is visible at the sample time. A view that is stale,
    unsynchronized, crossed or outside its snapshot range makes the sample missing.
    """

    start, cutoff = _STAMP.validate_python(start), _STAMP.validate_python(as_of)
    if (
        step <= timedelta(0)
        or required < 1
        or not 1 <= stale_after <= VALIDITY_STEPS
        or cutoff < start
    ):
        raise ValueError("positive step, requirement and staleness and a later cutoff required")
    if not views:
        raise ValueError("book sampling requires views")
    instrument = views[0].instrument
    if any(view.instrument != instrument for view in views):
        raise ValueError("book sampling cannot mix instruments")
    known = sorted(
        (view for view in views if view.available_at is not None),
        key=lambda view: (view.available_at, view.observed_at),
    )
    series = SeriesId(
        venue=instrument.venue,
        market=instrument.market,
        instrument=instrument.symbol,
        source=BOOK_SOURCE,
        dataset=f"sampled-top{top_n}-band{band_bps}bps",
        version="1",
        unit=instrument.base_asset,
    )
    points: list[BookSample | None] = []
    index = 0
    candidate: DepthView | None = None
    moment = start + step
    while moment <= cutoff:
        while index < len(known) and (view := known[index]).available_at is not None:
            if view.available_at > moment:
                break
            if candidate is None or (view.observed_at, view.update_id or 0) >= (
                candidate.observed_at,
                candidate.update_id or 0,
            ):
                candidate = view
            index += 1
        metrics = None
        if candidate is not None:
            try:
                metrics = analyze_book(
                    candidate, as_of=moment, max_age=max_age, top_n=top_n, band_bps=band_bps
                )
            except ValueError:
                metrics = None
        points.append(None if metrics is None else BookSample(moment, metrics))
        moment += step
    missing = sum(1 for point in points if point is None)
    run: list[BookSample] = []
    for point in reversed(points):
        if point is None:
            if run:
                break
            continue
        run.append(point)
    run.reverse()
    gap = bool(run) and any(point is not None for point in points[: points.index(run[0])])
    samples = tuple(run)
    quality: EvidenceQuality
    if not samples:
        quality, note = "unavailable", "no qualified book sample at the cutoff"
    elif cutoff >= samples[-1].at + step * stale_after:
        quality, note = "stale", "the last book sample is stale"
    elif len(samples) < required:
        quality = "gap" if gap else "warm_up"
        note = f"{len(samples)} contiguous samples, {required} required"
    else:
        quality, note = "valid", ""
    return BookWindow(series, step, cutoff, samples, quality, note, missing)


class Window(Protocol):
    @property
    def series(self) -> SeriesId: ...
    @property
    def step(self) -> timedelta: ...
    @property
    def as_of(self) -> datetime: ...
    @property
    def quality(self) -> EvidenceQuality: ...
    @property
    def note(self) -> str: ...
    @property
    def last_end(self) -> datetime: ...
    def evidence_input(self) -> EvidenceInput: ...
    def references(self) -> tuple[str, ...]: ...


def _has_data(window: Window) -> bool:
    if isinstance(window, FlowWindow):
        return bool(window.buckets)
    if isinstance(window, BookWindow):
        return bool(window.samples)
    raise TypeError("unsupported window")


def classify_windows[W: Window](
    windows: tuple[W, ...],
    method: Method,
    config: BaseModel,
    rule: Callable[[tuple[W, ...]], Finding],
    *,
    nature: Nature,
) -> MarketEvidence:
    """Publish ``rule`` on valid windows sharing one cutoff and step, else abstain."""

    if not windows:
        raise ValueError("at least one window is required")
    as_of, step = windows[0].as_of, windows[0].step
    if any(window.as_of != as_of or window.step != step for window in windows):
        raise ValueError("windows must share the cutoff and the step")
    inputs = tuple(window.evidence_input() for window in windows if _has_data(window))
    quality: EvidenceQuality = "valid"
    note = ""
    for window in windows:
        if window.quality != "valid":
            quality, note = window.quality, f"abstained: {window.quality} input ({window.note})"
            break
    if quality == "valid" and any(
        as_of >= expires(window.last_end, step, method.validity_bars) for window in windows
    ):
        quality, note = "stale", "abstained: stale input (evidence would already be expired)"
    finding: Finding | None = None
    if quality == "valid":
        with localcontext(_CONTEXT):
            try:
                finding = rule(windows)
            except WarmUp as exc:
                quality, note = "warm_up", f"abstained: {exc}"
            except MissingInput as exc:
                quality, note = "insufficient", f"abstained: {exc}"
            except ValueError as exc:
                quality, note = "domain", f"abstained: {exc}"
    if finding is not None and finding.state not in method.states:
        raise RuntimeError(f"{method.name} produced an undeclared state: {finding.state}")
    research_only = any(window.series.market != "spot" for window in windows)
    explanation = finding.explanation if finding else note
    if research_only:
        explanation = f"{explanation}; {RESEARCH_ONLY_NOTE}"
    return MarketEvidence(
        family=method.family,
        method=method.name,
        method_version=method.version,
        instrument="+".join(dict.fromkeys(window.series.instrument for window in windows)),
        market="+".join(dict.fromkeys(window.series.market for window in windows)),
        horizon=step,
        as_of=as_of,
        available_at=max(item.available_at for item in inputs) if finding else None,
        valid_until=(
            min(expires(window.last_end, step, method.validity_bars) for window in windows)
            if finding
            else None
        ),
        inputs=inputs,
        parameters=parameter_items(config),
        quality=quality,
        state=finding.state if finding else UNKNOWN,
        strength=finding.strength if finding else None,
        margin=finding.margin if finding else None,
        measurements=tuple(
            Measurement(name=name, value=value, unit=unit)
            for name, (value, unit) in (finding.measurements.items() if finding else ())
        ),
        contradictions=finding.contradictions if finding else (),
        nature=nature,
        references=tuple(
            dict.fromkeys(
                ref for window in windows if _has_data(window) for ref in window.references()
            )
        ),
        explanation=explanation,
    )


def median(values: Sequence[Decimal]) -> Decimal:
    ordered = sorted(values)
    middle = len(ordered) // 2
    if len(ordered) % 2:
        return ordered[middle]
    return (ordered[middle - 1] + ordered[middle]) / 2


def sign(value: Decimal) -> int:
    return (value > 0) - (value < 0)
