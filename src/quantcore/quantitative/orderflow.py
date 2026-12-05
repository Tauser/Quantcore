"""Registry and descriptive alignment of trade and visible-book evidence."""

from dataclasses import dataclass
from types import MappingProxyType
from typing import Literal

from quantcore.domain.microstructure import MicroContract
from quantcore.domain.ohlcv import ExactDecimal, UTCTimestamp
from quantcore.quantitative.orderflow_book_changes import BookChange
from quantcore.quantitative.orderflow_trades import TradeCoverage, TradeFlowResult


@dataclass(frozen=True, slots=True)
class OrderFlowSpec:
    source: Literal["trades", "book", "trades_and_book"]
    measures: tuple[str, ...]
    version: str = "1"


REGISTRY = MappingProxyType(
    {
        "trade_flow": OrderFlowSpec(
            "trades", ("aggression", "delta", "notional", "vwap", "frequency", "size_distribution")
        ),
        "cumulative_volume_delta": OrderFlowSpec("trades", ("cumulative_base", "cumulative_quote")),
        "volume_profile": OrderFlowSpec("trades", ("base", "quote", "delta", "poc", "val", "vah")),
        "analyze_book": OrderFlowSpec(
            "book", ("quotes", "spread", "mid", "microprice", "depth", "imbalance", "concentration")
        ),
        "compare_book": OrderFlowSpec(
            "book", ("level_changes", "ofi", "frequency", "quote_changes")
        ),
        "estimate_execution": OrderFlowSpec("book", ("visible_fill", "vwap", "slippage", "impact")),
        "compare_observed_flow": OrderFlowSpec("trades_and_book", ("trade_delta", "ofi")),
    }
)


class FlowComparison(MicroContract):
    version: Literal["1"] = "1"
    alignment: Literal["trade_event_vs_book_receipt"] = "trade_event_vs_book_receipt"
    start: UTCTimestamp
    end: UTCTimestamp
    as_of: UTCTimestamp
    book: BookChange
    trade_revision: str
    trade_coverage: TradeCoverage
    trade_delta_base: ExactDecimal | None


def compare_observed_flow(book: BookChange, trades: TradeFlowResult) -> FlowComparison:
    """Place aligned observations side by side without attributing level changes to trades."""
    if (
        trades.instrument != book.instrument
        or trades.as_of != book.as_of
        or trades.start != book.previous_observed_at
        or trades.end != book.observed_at
        or trades.phase != "closed"
    ):
        raise ValueError("flow comparison requires the same instrument, window and decision cutoff")
    return FlowComparison(
        start=trades.start,
        end=trades.end,
        as_of=trades.as_of,
        book=book,
        trade_revision=trades.revision,
        trade_coverage=trades.coverage,
        trade_delta_base=trades.metrics.delta_base if trades.metrics is not None else None,
    )
