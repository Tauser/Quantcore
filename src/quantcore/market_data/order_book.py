"""Sequencing of Binance depth feeds within the snapshot's known price range."""

from decimal import Decimal

from quantcore.domain.microstructure import (
    BestQuote,
    BookDelta,
    BookLevels,
    BookSnapshot,
    BookState,
    Market,
    PriceLevel,
)


class BookInvalid(Exception):
    """The current book must be discarded and bootstrapped again."""


class LocalBook:
    def __init__(self, market: Market, snapshot: BookSnapshot) -> None:
        if not snapshot.bids or not snapshot.asks:
            raise BookInvalid("empty_snapshot_side")
        self._market = market
        self._generation = snapshot.generation
        self._update_id = snapshot.update_id
        self._bid_floor = min(level.price for level in snapshot.bids)
        self._ask_ceiling = max(level.price for level in snapshot.asks)
        self._capacity = snapshot.depth_limit * 4
        self._bids = {level.price: level for level in snapshot.bids}
        self._asks = {level.price: level for level in snapshot.asks}
        self._bridged = False
        self._invalid = False

    def observed_levels(self) -> BookLevels:
        """Return immutable levels of a bridged generation within its known range."""
        if not self._bridged or self._invalid:
            raise BookInvalid("book depth requires a synchronized generation")
        return BookLevels(
            bids=tuple(self._bids[price] for price in sorted(self._bids, reverse=True)),
            asks=tuple(self._asks[price] for price in sorted(self._asks)),
        )

    def apply(self, delta: BookDelta) -> BookState | None:
        if self._invalid:
            raise BookInvalid("discarded_generation")
        try:
            return self._apply(delta)
        except BookInvalid:
            self._invalid = True
            raise

    def _apply(self, delta: BookDelta) -> BookState | None:
        if delta.generation != self._generation:
            raise BookInvalid("wrong_generation")
        previous = self._update_id
        futures = self._market == "usd-m-futures"
        if (delta.previous_update_id is not None) != futures:
            raise BookInvalid("wrong_market_sequence")
        if not self._bridged:
            boundary = previous if futures else previous + 1
            if delta.last_update_id < boundary:
                return None
            if delta.first_update_id > boundary:
                raise BookInvalid("snapshot_bridge_gap")
        elif delta.last_update_id <= previous:
            # Ignore stale broadcasts. Any missing future link still requires a new snapshot.
            return None
        elif (
            delta.previous_update_id != previous
            if futures
            else delta.first_update_id > previous + 1
        ):
            raise BookInvalid("delta_gap")

        self._replace(self._bids, delta.bids, bid=True)
        self._replace(self._asks, delta.asks, bid=False)
        if not self._bids or not self._asks:
            raise BookInvalid("snapshot_range_exhausted")
        if max(len(self._asks), len(self._bids)) > self._capacity:
            raise BookInvalid("book_capacity")
        bid, ask = self._bids[max(self._bids)], self._asks[min(self._asks)]
        if bid.price >= ask.price:
            raise BookInvalid("crossed_book")
        self._update_id = delta.last_update_id
        self._bridged = True
        return BookState(
            generation=self._generation,
            state="synchronized",
            update_id=self._update_id,
            best=BestQuote(bid=bid, ask=ask),
        )

    def _replace(
        self, side: dict[Decimal, PriceLevel], updates: tuple[PriceLevel, ...], *, bid: bool
    ) -> None:
        for level in updates:
            covered = level.price >= self._bid_floor if bid else level.price <= self._ask_ceiling
            if covered:
                if level.quantity:
                    side[level.price] = level
                else:
                    side.pop(level.price, None)
