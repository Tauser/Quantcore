"""Compare trade-flow metrics with audited individual trades for a frozen cut."""

import argparse
import json
from datetime import datetime
from decimal import Decimal, localcontext
from hashlib import sha256
from pathlib import Path
from tempfile import TemporaryDirectory

from audit_microstructure import observations_at

from quantcore.domain.microstructure import Market, Trade
from quantcore.market_data.micro_sqlite import SQLiteMicroStore
from quantcore.quantitative.orderflow_trades import trade_flow

_QUALIFIED: dict[str, Market] = {
    "a744b708f97fb3d0e5ac00fb74b7b7062094afd3c01397240b7edcb4e2d50b71": "spot",
    "c6fc647864d05d0360ae6f8e491375ae98ceb3359324a90d234209f6939c92d2": "usd-m-futures",
}
_START = datetime.fromisoformat("2026-11-30T19:36:00Z")
_END = datetime.fromisoformat("2026-11-30T19:36:20Z")
_CUTOFF = datetime.fromisoformat("2026-11-30T19:37:37Z")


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
            metrics = result.metrics
            if metrics is None:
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
                ):
                    raise ValueError("order flow disagrees with independent trade totals")
            output[symbol] = {
                "observed_records": metrics.record_count,
                "missing_between_observed_ids": result.coverage.missing_ids,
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
