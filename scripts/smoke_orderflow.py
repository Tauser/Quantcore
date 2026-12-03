"""Compare trade-flow metrics with audited individual trades for a frozen cut."""

import argparse
import json
from datetime import datetime, timedelta
from decimal import Decimal, localcontext
from hashlib import sha256
from itertools import pairwise
from pathlib import Path
from tempfile import TemporaryDirectory

from audit_microstructure import observations_at

from quantcore.domain.microstructure import Market, Trade
from quantcore.market_data.book_evidence import replay_book_depth
from quantcore.market_data.micro_sqlite import SQLiteMicroStore
from quantcore.quantitative.orderflow_book import analyze_book, estimate_execution
from quantcore.quantitative.orderflow_book_changes import compare_book
from quantcore.quantitative.orderflow_cvd import cumulative_volume_delta
from quantcore.quantitative.orderflow_profile import volume_profile
from quantcore.quantitative.orderflow_trades import select_trades, trade_flow

_QUALIFIED: dict[str, Market] = {
    "a744b708f97fb3d0e5ac00fb74b7b7062094afd3c01397240b7edcb4e2d50b71": "spot",
    "c6fc647864d05d0360ae6f8e491375ae98ceb3359324a90d234209f6939c92d2": "usd-m-futures",
}
_START = datetime.fromisoformat("2026-11-30T19:36:00Z")
_END = datetime.fromisoformat("2026-11-30T19:36:20Z")
_CUTOFF = datetime.fromisoformat("2026-11-30T19:37:37Z")
_MAX_AGE = timedelta(seconds=10)


def _book_checks(store, market, symbol, instrument):
    views = tuple(
        replay_book_depth(
            observations_at(store, market, symbol, _CUTOFF), instrument=instrument, as_of=_CUTOFF
        )
    )
    if not views:
        raise ValueError("no book generation reconstructed")
    for view in views:
        cutoff = view.available_at
        metrics = analyze_book(view, as_of=cutoff, max_age=_MAX_AGE)
        bid, ask = max(x.price for x in view.bids), min(x.price for x in view.asks)
        if (metrics.bid, metrics.ask, metrics.spread) != (bid, ask, ask - bid):
            raise ValueError("book quote differs from known depth")
    changes = 0
    for previous, current in pairwise(views):
        if previous.generation != current.generation or previous.update_id != current.predecessor:
            continue
        cutoff = max(previous.available_at, current.available_at)
        change = compare_book(previous, current, as_of=cutoff, max_age=_MAX_AGE)
        if change.previous_update_id != previous.update_id or change.update_id != current.update_id:
            raise ValueError("book change lost its generation reference")
        changes += 1
    sample = views[-1]
    best_ask = min(sample.asks, key=lambda level: level.price)
    estimate = estimate_execution(
        sample,
        side="buy",
        quantity=best_ask.quantity,
        as_of=sample.available_at,
        max_age=_MAX_AGE,
    )
    if estimate.filled_base != best_ask.quantity or estimate.average_price != best_ask.price:
        raise ValueError("visible-depth estimate disagrees with an exact single-level sweep")
    return {"book_views": len(views), "adjacent_ofi": changes, "theoretical_sweeps": 1}


def smoke(path: Path) -> dict[str, object]:
    raw = path.read_bytes()
    digest = sha256(raw).hexdigest()
    market = _QUALIFIED.get(digest)
    if market is None:
        raise ValueError("microstructure snapshot hash is absent from the F2.3 entry audit")
    output = {}
    with TemporaryDirectory() as work:
        target = Path(work) / "snapshot.sqlite"
        target.write_bytes(raw)
        store = SQLiteMicroStore(target)
        for symbol in ("BTCUSDT", "ETHUSDT"):
            conflicts = store.trade_conflict_status(market, symbol, "trade", as_of=_CUTOFF)
            if conflicts.effective or conflicts.legacy or conflicts.pending_at_read:
                raise ValueError("audited trade series has quarantined or pending conflicts")
            rows = tuple(observations_at(store, market, symbol, _CUTOFF, "trade"))
            if not rows:
                raise ValueError("empty audited trade series")
            result = trade_flow(
                rows,
                instrument=rows[0].instrument,
                feed="trade",
                start=_START,
                end=_END,
                as_of=_CUTOFF,
            )
            selection = select_trades(
                rows,
                instrument=rows[0].instrument,
                feed="trade",
                start=_START,
                end=_END,
                as_of=_CUTOFF,
            )
            cadence = timedelta(seconds=5)
            cvd = cumulative_volume_delta(selection, reset_every=cadence)
            # A common exact grid for these frozen prices; aggregate into 1 USDT bins.
            profile_result = volume_profile(
                selection, tick_size=Decimal("0.00000001"), ticks_per_bin=100_000_000
            )
            metrics = result.metrics
            profile = profile_result.profile
            if metrics is None or profile is None:
                raise ValueError("no metrics for the audited sample")
            chosen = [
                row.data
                for row in rows
                if isinstance(row.data, Trade)
                and row.provenance.event_at is not None
                and _START <= row.provenance.event_at < _END
            ]
            with localcontext() as context:
                context.prec = 80
                buy = sum((row.quantity for row in chosen if not row.buyer_is_maker), Decimal(0))
                sell = sum((row.quantity for row in chosen if row.buyer_is_maker), Decimal(0))
                notional = sum((row.quantity * row.price for row in chosen), Decimal(0))
                vwap = notional / (buy + sell)
                if (
                    metrics.record_count != len(chosen)
                    or metrics.buy_base != buy
                    or metrics.sell_base != sell
                    or metrics.total_notional != notional
                    or metrics.vwap is None
                    or abs(metrics.vwap - vwap) > Decimal("1e-40")
                    or profile.total_base != buy + sell
                    or profile.total_quote != notional
                    or len(cvd.points) != len(chosen)
                ):
                    raise ValueError("order flow disagrees with independent trade totals")
                reset_at = cvd.points[-1].reset_at
                independent_delta = sum(
                    row.data.quantity * (-1 if row.data.buyer_is_maker else 1)
                    for row in rows
                    if isinstance(row.data, Trade)
                    and row.provenance.event_at is not None
                    and reset_at <= row.provenance.event_at < _END
                )
                if cvd.points[-1].base != independent_delta:
                    raise ValueError("CVD differs from the independent last reset")
            output[symbol] = {
                "observed_records": metrics.record_count,
                "missing_between_observed_ids": result.coverage.missing_ids,
                "profile_bins": len(profile.bins),
                "cvd_points": len(cvd.points),
                **_book_checks(store, market, symbol, rows[0].instrument),
            }
    return {
        "market": market,
        "cutoff": _CUTOFF.isoformat(),
        "window": [_START.isoformat(), _END.isoformat()],
        "series": output,
    }


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--snapshot", type=Path, required=True)
    print(json.dumps(smoke(parser.parse_args().snapshot), sort_keys=True))


if __name__ == "__main__":
    main()
