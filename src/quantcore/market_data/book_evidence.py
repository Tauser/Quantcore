"""Replay visible book generations into point-in-time quantitative depth views."""

from collections.abc import Iterable, Iterator
from dataclasses import dataclass
from datetime import datetime

from pydantic import TypeAdapter

from quantcore.domain.microstructure import (
    AggregateTrade,
    BookDelta,
    BookSnapshot,
    BookState,
    MicroInstrument,
    MicroObservation,
    Trade,
)
from quantcore.domain.ohlcv import UTCTimestamp
from quantcore.market_data.order_book import BookInvalid, LocalBook
from quantcore.quantitative.orderflow_book import DepthView

_STAMP = TypeAdapter[datetime](UTCTimestamp)


@dataclass
class _Generation:
    book: LocalBook
    snapshot: BookSnapshot
    available_at: datetime
    state: BookState | None = None
    predecessor: int | None = None


def replay_book_depth(
    observations: Iterable[MicroObservation], *, instrument: MicroInstrument, as_of: datetime
) -> Iterator[DepthView]:
    """Use persisted cursor order. Yield states only when their complete chain is visible."""
    cutoff = _STAMP.validate_python(as_of)
    live: dict[str, _Generation] = {}
    discarded: set[str] = set()
    for observation in observations:
        if observation.instrument != instrument:
            raise ValueError("book replay cannot mix instruments")
        data, provenance = observation.data, observation.provenance
        if isinstance(data, (Trade, AggregateTrade)):
            continue
        receipt = provenance.committed_at
        if provenance.quality != "qualified" or receipt is None or receipt > cutoff:
            continue
        generation = data.generation
        if generation in discarded:
            continue
        try:
            if isinstance(data, BookSnapshot):
                if generation in live:
                    raise BookInvalid("duplicate generation seed")
                live[generation] = _Generation(LocalBook(instrument.market, data), data, receipt)
                continue
            current = live.get(generation)
            if current is None:
                continue
            if isinstance(data, BookDelta):
                updated = current.book.apply(data)
                if updated is not None:
                    current.predecessor = (
                        current.state.update_id if current.state is not None else None
                    )
                    current.state = updated
                    current.available_at = max(current.available_at, receipt)
                continue
            if data.state != "synchronized" or current.state != data:
                raise BookInvalid("book state differs from the replayed generation")
            levels = current.book.observed_levels()
            yield DepthView(
                instrument=instrument,
                generation=generation,
                update_id=data.update_id,
                predecessor=current.predecessor,
                state=data.state,
                observed_at=provenance.received_at,
                available_at=max(current.available_at, receipt),
                bid_floor=min(level.price for level in current.snapshot.bids),
                ask_ceiling=max(level.price for level in current.snapshot.asks),
                bids=levels.bids,
                asks=levels.asks,
            )
        except BookInvalid:
            live.pop(generation, None)
            discarded.add(generation)
