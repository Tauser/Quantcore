"""Selected features over point-in-time book views and aligned trades."""

from collections.abc import Iterable
from datetime import datetime, timedelta
from decimal import Decimal
from typing import Literal

from quantcore.domain.microstructure import MicroObservation, TradeKind
from quantcore.quantitative.feature_registry import FEATURE_REGISTRY, FeatureDefinition, FeatureKey
from quantcore.quantitative.orderflow import FlowComparison, compare_observed_flow
from quantcore.quantitative.orderflow_book import (
    BookMetrics,
    DepthView,
    ExecutionEstimate,
    analyze_book,
    estimate_execution,
)
from quantcore.quantitative.orderflow_book_changes import (
    BookChange,
    _compare_book,
    _validate_book_window,
)
from quantcore.quantitative.orderflow_trades import TradeFlowResult, trade_flow

type BookFeatureResult = (
    BookMetrics | BookChange | ExecutionEstimate | TradeFlowResult | FlowComparison
)


def evaluate_book_features_as_of(
    selected: tuple[FeatureKey, ...],
    latest: DepthView,
    *,
    previous: DepthView | None = None,
    as_of: datetime,
    max_age: timedelta,
    top_n: int = 5,
    band_bps: Decimal = Decimal(10),
    side: Literal["buy", "sell"] | None = None,
    quantity: Decimal | None = None,
    trades: Iterable[MicroObservation] | None = None,
    feed: TradeKind | None = None,
) -> tuple[BookFeatureResult, ...]:
    """Evaluate exact versions in selection order using one cutoff.

    Trade flow uses the half-open interval between two qualified adjacent book
    observations. An explicitly empty iterable retains partial coverage.
    """

    def compute(
        definition: FeatureDefinition, upstream: tuple[BookFeatureResult, ...]
    ) -> BookFeatureResult:
        match definition.id, definition.version, upstream:
            case "orderflow.analyze_book", "1", ():
                return analyze_book(
                    latest, as_of=as_of, max_age=max_age, top_n=top_n, band_bps=band_bps
                )
            case "orderflow.compare_book", "1", (BookMetrics() as metrics,):
                if previous is None:
                    raise ValueError("book dynamics require a previous book view")
                return _compare_book(
                    previous,
                    latest,
                    as_of=as_of,
                    max_age=max_age,
                    top_n=top_n,
                    latest_metrics=metrics,
                )
            case "orderflow.estimate_execution", "1", ():
                if side is None or quantity is None:
                    raise ValueError("execution estimate requires a side and quantity")
                return estimate_execution(
                    latest, side=side, quantity=quantity, as_of=as_of, max_age=max_age
                )
            case "orderflow.trade_flow", "1", ():
                if previous is None or trades is None or feed is None:
                    raise ValueError(
                        "aligned trade flow requires a previous book view, trades and feed"
                    )
                _validate_book_window(previous, latest, as_of=as_of, max_age=max_age)
                return trade_flow(
                    trades,
                    instrument=latest.instrument,
                    feed=feed,
                    start=previous.observed_at,
                    end=latest.observed_at,
                    as_of=as_of,
                )
            case "orderflow.compare_observed_flow", "1", (
                BookChange() as book,
                TradeFlowResult() as flow,
            ):
                return compare_observed_flow(book, flow)
        raise ValueError(
            f"unsupported book feature or dependencies: {(definition.id, definition.version)}"
        )

    return FEATURE_REGISTRY.evaluate(selected, compute)
