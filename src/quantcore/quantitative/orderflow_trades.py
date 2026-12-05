"""Point-in-time metrics on observed records from one trade population.

Intervals are [start, end) in execution time. Closed intervals can be revised by
later durable observations. Coverage describes only the supplied evidence.
Quote notional is price times base quantity for both feeds. Sizes and size
percentiles use base quantity per observed record. Frequencies divide by the
elapsed part of the requested window (including empty periods).
"""

from collections import Counter, defaultdict
from collections.abc import Iterable
from datetime import datetime, timedelta
from decimal import Decimal
from fractions import Fraction
from hashlib import sha256
from typing import Literal

from pydantic import TypeAdapter

from quantcore.domain.microstructure import (
    AggregateTrade,
    MicroContract,
    MicroInstrument,
    MicroObservation,
    Trade,
    TradeKind,
)
from quantcore.domain.ohlcv import ExactDecimal, UTCTimestamp
from quantcore.quantitative.metrics import _decimal, _fraction, calculate

_STAMP = TypeAdapter[datetime](UTCTimestamp)
_ZERO = Fraction(0)
type _Candidate = tuple[datetime, datetime, Trade | AggregateTrade]


class ObservedTrade(MicroContract):
    id: int
    event_at: UTCTimestamp
    available_at: UTCTimestamp
    price: ExactDecimal
    quantity: ExactDecimal
    aggressor_side: Literal["buy", "sell"]
    rpi_quantity: ExactDecimal | None


class TradeCoverage(MicroContract):
    qualification: Literal["partial_observed"] = "partial_observed"
    population: Literal["order_book_trades", "aggregate"]
    observed_ids: tuple[int, ...]
    missing_ids: int
    conflicts: tuple[int, ...]
    rpi_coverage: Literal["unknown", "partial", "reported"]
    rpi_classified_records: int
    known_rpi_base_volume: ExactDecimal | None


class TradeWindow(MicroContract):
    version: Literal["1"] = "1"
    revision: str
    instrument: MicroInstrument
    feed: TradeKind
    start: UTCTimestamp
    end: UTCTimestamp
    as_of: UTCTimestamp
    phase: Literal["provisional", "closed"]
    coverage: TradeCoverage


class TradeSelection(TradeWindow):
    records: tuple[ObservedTrade, ...]


class SizeFrequency(MicroContract):
    size_base: ExactDecimal
    count: int


class TradeMetrics(MicroContract):
    buy_base: ExactDecimal
    sell_base: ExactDecimal
    buy_quote: ExactDecimal
    sell_quote: ExactDecimal
    delta_base: ExactDecimal
    delta_quote: ExactDecimal
    delta_percent: ExactDecimal | None
    buy_sell_ratio: ExactDecimal | None
    record_count: int
    records_per_second: ExactDecimal | None
    total_notional: ExactDecimal
    vwap: ExactDecimal | None
    mean_size: ExactDecimal | None
    median_size: ExactDecimal | None
    p25_size: ExactDecimal | None
    p75_size: ExactDecimal | None
    p95_size: ExactDecimal | None
    size_distribution: tuple[SizeFrequency, ...]
    aggressive_buy_share: ExactDecimal | None
    buy_record_share: ExactDecimal | None


class TradeFlowResult(TradeWindow):
    metrics: TradeMetrics | None


def _content(value: object) -> str:
    """Scale-independent canonical text for a version key."""
    if isinstance(value, Decimal):
        # Validate magnitude consistently with the quantitative foundation.
        _fraction(value)
        parts = value.as_tuple()
        number = "".join(map(str, parts.digits)).rstrip("0")
        if not number:
            return "0"
        return f"{parts.sign}:{number}:{value.adjusted()}"
    if isinstance(value, datetime):
        return value.isoformat()
    return str(value)


def _merge(
    identifier: int, candidates: list[_Candidate]
) -> tuple[ObservedTrade | None, tuple[tuple[str, ...], ...]]:
    # Retried deliveries can add optional REST/WS fields. Two different known
    # values for any one field, including execution time, conflict at this cutoff.
    seen: dict[str, dict[str, datetime]] = defaultdict(dict)
    for event, receipt, data in candidates:
        for key, value in {"event_at": event, **data.model_dump()}.items():
            if value is not None:
                content = _content(value)
                prior = seen[key].get(content)
                if prior is None or receipt < prior:
                    seen[key][content] = receipt
    signature = tuple((key, *sorted(seen[key])) for key in sorted(seen))
    if any(len(values) != 1 for values in seen.values()):
        return None, signature
    event, _, first = candidates[0]
    rpi: Decimal | None = None
    for _, _, data in candidates:
        if isinstance(data, Trade) and data.is_rpi is not None:
            rpi = data.quantity if data.is_rpi else Decimal(0)
            break
        if isinstance(data, AggregateTrade) and data.non_rpi_quantity is not None:
            rpi = _decimal(_fraction(data.quantity) - _fraction(data.non_rpi_quantity))
            break
    return ObservedTrade(
        id=identifier,
        event_at=event,
        available_at=max(next(iter(field.values())) for field in seen.values()),
        price=first.price,
        quantity=first.quantity,
        aggressor_side=first.aggressor_side,
        rpi_quantity=rpi,
    ), signature


def select_trades(
    observations: Iterable[MicroObservation],
    *,
    instrument: MicroInstrument,
    feed: TradeKind,
    start: datetime,
    end: datetime,
    as_of: datetime,
) -> TradeSelection:
    start, end, as_of = (_STAMP.validate_python(t) for t in (start, end, as_of))
    if start >= end or as_of < start or feed not in ("trade", "aggregate_trade"):
        raise ValueError("trade selection requires a valid feed, interval and cutoff")
    groups: dict[int, list[_Candidate]] = defaultdict(list)
    population: Literal["order_book_trades", "aggregate"] = (
        "order_book_trades" if feed == "trade" else "aggregate"
    )
    for observation in observations:
        data = observation.data
        if (
            observation.instrument != instrument
            or not isinstance(data, (Trade, AggregateTrade))
            or data.kind != feed
        ):
            raise ValueError("trade selection cannot mix instruments or feeds")
        provenance = observation.provenance
        event, receipt = provenance.event_at, provenance.committed_at
        if provenance.quality != "qualified" or receipt is None or receipt > as_of:
            continue
        if event is None or event > receipt or provenance.coverage != population:
            raise ValueError("inconsistent trade event or source coverage")
        identifier = data.trade_id if isinstance(data, Trade) else data.aggregate_trade_id
        groups[identifier].append((event, receipt, data))

    digest = sha256()
    digest.update(repr((instrument.model_dump_json(), feed, start, end, min(as_of, end))).encode())
    records = []
    observed_ids = []
    conflicts = []
    for identifier, candidates in sorted(groups.items()):
        # A version moving execution across a boundary affects both windows.
        if not any(start <= event < end for event, _, _ in candidates):
            continue
        observed_ids.append(identifier)
        record, signature = _merge(identifier, candidates)
        digest.update(repr((identifier, signature)).encode())
        if record is None:
            conflicts.append(identifier)
        else:
            records.append(record)
    classified = [r.rpi_quantity for r in records if r.rpi_quantity is not None]
    coverage = TradeCoverage(
        population=population,
        observed_ids=tuple(observed_ids),
        missing_ids=observed_ids[-1] - observed_ids[0] + 1 - len(observed_ids)
        if observed_ids
        else 0,
        conflicts=tuple(conflicts),
        rpi_coverage="unknown"
        if not classified
        else "reported"
        if len(classified) == len(observed_ids)
        else "partial",
        rpi_classified_records=len(classified),
        known_rpi_base_volume=_decimal(sum(map(_fraction, classified), _ZERO))
        if classified
        else None,
    )
    return TradeSelection(
        revision=digest.hexdigest(),
        instrument=instrument,
        feed=feed,
        start=start,
        end=end,
        as_of=as_of,
        phase="provisional" if as_of < end else "closed",
        coverage=coverage,
        records=tuple(sorted(records, key=lambda r: (r.event_at, r.id))),
    )


def _ratio(numerator: Fraction, denominator: Fraction) -> Decimal | None:
    return _decimal(numerator / denominator) if denominator else None


def _metrics(selection: TradeSelection) -> TradeMetrics:
    buys = sells = buy_quote = sell_quote = _ZERO
    buy_count = 0
    for record in selection.records:
        size = _fraction(record.quantity)
        notional = size * _fraction(record.price)
        if record.aggressor_side == "buy":
            buys += size
            buy_quote += notional
            buy_count += 1
        else:
            sells += size
            sell_quote += notional
    size_total, quote_total = buys + sells, buy_quote + sell_quote
    count = len(selection.records)
    duration = min(selection.end, selection.as_of) - selection.start
    seconds = Fraction(duration // timedelta(microseconds=1), 1_000_000)
    sizes = tuple(record.quantity for record in selection.records)

    def percentile(p: int) -> Decimal | None:
        return calculate("percentile", sizes, percentile=Decimal(p)) if sizes else None

    return TradeMetrics(
        buy_base=_decimal(buys),
        sell_base=_decimal(sells),
        buy_quote=_decimal(buy_quote),
        sell_quote=_decimal(sell_quote),
        delta_base=_decimal(buys - sells),
        delta_quote=_decimal(buy_quote - sell_quote),
        delta_percent=_ratio(100 * (buys - sells), size_total),
        buy_sell_ratio=_ratio(buys, sells),
        record_count=count,
        records_per_second=_ratio(Fraction(count), seconds),
        total_notional=_decimal(quote_total),
        vwap=_ratio(quote_total, size_total),
        mean_size=_ratio(size_total, Fraction(count)),
        median_size=percentile(50),
        p25_size=percentile(25),
        p75_size=percentile(75),
        p95_size=percentile(95),
        size_distribution=tuple(
            SizeFrequency(size_base=_decimal(_fraction(size)), count=occurrences)
            for size, occurrences in sorted(Counter(sizes).items())
        ),
        aggressive_buy_share=_ratio(buys, size_total),
        buy_record_share=_ratio(Fraction(buy_count), Fraction(count)),
    )


def trade_flow(
    observations: Iterable[MicroObservation],
    *,
    instrument: MicroInstrument,
    feed: TradeKind,
    start: datetime,
    end: datetime,
    as_of: datetime,
) -> TradeFlowResult:
    selection = select_trades(
        observations, instrument=instrument, feed=feed, start=start, end=end, as_of=as_of
    )
    return trade_flow_from_selection(selection)


def trade_flow_from_selection(selection: TradeSelection) -> TradeFlowResult:
    """Compute flow over previously selected point-in-time evidence."""
    return TradeFlowResult(
        **selection.model_dump(exclude={"records"}),
        metrics=_metrics(selection)
        if selection.records and not selection.coverage.conflicts
        else None,
    )
