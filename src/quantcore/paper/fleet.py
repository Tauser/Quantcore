"""One isolated paper account per strategy over the same candles (F7.2).

Strategies compete for the same instrument inside one account (one open position per
instrument), so their results would depend on who signalled first. A fleet removes that:
every strategy runs in its own account, with its own journal, on the same window,
universe, data and execution and risk premises, and the candles are broadcast to all of
them. Nothing here selects a winner; the report lists every strategy that ran.
"""

from collections.abc import Callable, Mapping, Sequence
from datetime import UTC, datetime
from pathlib import Path

from quantcore.paper.config import PaperConfig
from quantcore.paper.engine import IngestResult, PaperEngine
from quantcore.paper.store import PaperStore
from quantcore.quantitative.indicator_types import IndicatorBar
from quantcore.strategy.engine import Strategy


class PaperFleet:
    def __init__(
        self,
        base: PaperConfig,
        strategies: Sequence[Strategy],
        directory: Path,
        *,
        now: Callable[[], datetime] = lambda: datetime.now(UTC),
    ) -> None:
        names = [s.definition.name for s in strategies]
        if not strategies or len(set(names)) != len(names):
            raise ValueError("a fleet needs distinct strategies")
        directory.mkdir(parents=True, exist_ok=True)
        self.base = base
        self.engines: dict[str, PaperEngine] = {}
        for strategy in strategies:
            name = strategy.definition.name
            config = base.model_copy(update={"account_id": f"{base.account_id}:{name}"})
            self.engines[name] = PaperEngine(
                config, PaperStore(directory / f"{name}.sqlite3"), [strategy], now=now
            )

    def set_connected(self, connected: bool, note: str = "") -> None:
        for engine in self.engines.values():
            engine.set_connected(connected, note)

    def ingest(self, key: str, bar: IndicatorBar, *, decide: bool = True) -> IngestResult:
        results = [engine.ingest(key, bar, decide=decide) for engine in self.engines.values()]
        odd = next((r for r in results if r.status != results[0].status), None)
        first = odd or results[0]  # a disagreement between accounts is never hidden
        return IngestResult(
            first.status,
            key,
            bar.open_at,
            processed=min(r.processed for r in results),
            signals=sum(r.signals for r in results),
            orders=sum(r.orders for r in results),
            blocked=tuple(sorted({b for r in results for b in r.blocked})),
        )

    def catch_up(self, history: Mapping[str, Sequence[IndicatorBar]]) -> int:
        return sum(engine.catch_up(history) for engine in self.engines.values())

    def reconcile(self) -> dict[str, dict[str, object]]:
        return {name: engine.reconcile() for name, engine in self.engines.items()}

    def status(self) -> dict[str, dict[str, object]]:
        return {name: engine.status() for name, engine in self.engines.items()}

    def close(self) -> None:
        for engine in self.engines.values():
            engine.close()
