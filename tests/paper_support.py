"""Synthetic fixtures shared by the F7 paper tests (never real market data)."""

import math
from collections.abc import Callable
from datetime import UTC, datetime, timedelta
from decimal import Decimal as D
from pathlib import Path

from quantcore.paper.config import GuardPolicy, PaperConfig
from quantcore.paper.engine import PaperEngine
from quantcore.paper.store import PaperStore
from quantcore.quantitative.indicator_types import IndicatorBar
from quantcore.risk.contracts import InstrumentSpec, RiskPolicy
from quantcore.strategy.engine import (
    Proposal,
    RuleInputs,
    Strategy,
    StrategyConfig,
    StrategyDefinition,
)
from quantcore.strategy.rules import Check, all_of

T0 = datetime(2026, 1, 1, tzinfo=UTC)
FIVE = timedelta(minutes=5)
BTC = "synthetic|spot|BTC/USDT"
ETH = "synthetic|spot|ETH/USDT"
MARGIN = "synthetic|usd-m|BTC/USDT"
DELAY = timedelta(seconds=2)


class Dip(Strategy):
    """Test strategy: long after a down close. Not a market rule."""

    definition = StrategyDefinition(
        name="test-dip",
        version="1",
        family="mean_reversion",
        description="synthetic fixture: long after a lower close",
        priority=50,
        requirements=(),
    )
    config_type = StrategyConfig

    def propose(self, inputs: RuleInputs) -> Proposal:
        bars = inputs.segment.bars
        dip = bars[-1].close < bars[-2].close
        outcome = all_of(Check("dip", dip, "last close below the previous one"))
        return Proposal(
            outcome=outcome,
            direction="long" if dip else None,
            score=D(50) if dip else None,
            explanation="synthetic dip",
            invalidation=("synthetic",),
        )


def spec(key: str = BTC, settlement: str = "asset") -> InstrumentSpec:
    venue, market, instrument = key.split("|")
    return InstrumentSpec(
        venue=venue,
        market=market,
        instrument=instrument,
        settlement=settlement,  # type: ignore[arg-type]
        tick_size=D("0.01"),
        lot_size=D("0.001"),
        min_quantity=D("0.001"),
        min_notional=D(5),
        source="declared-synthetic",
    )


def price(index: int, base: float = 100.0, phase: float = 0.0) -> float:
    return base + 1.2 * math.sin(index / 5 + phase) + 0.5 * math.sin(index * 1.7 + phase)


def bar(
    index: int, key_phase: float = 0.0, base: float = 100.0, volume: str = "1000"
) -> IndicatorBar:
    opened = T0 + FIVE * index
    first = D(str(round(price(index - 1, base, key_phase), 2)))
    last = D(str(round(price(index, base, key_phase), 2)))
    return IndicatorBar(
        open_at=opened,
        end_at=opened + FIVE,
        available_at=opened + FIVE + DELAY,
        open=first,
        high=max(first, last) + D("0.3"),
        low=min(first, last) - D("0.3"),
        close=last,
        base_volume=D(volume),
        reference=f"synthetic-{index}",
    )


def config(*specs: InstrumentSpec, **update: object) -> PaperConfig:
    data: dict[str, object] = {
        "account_id": "test-account",
        "label": "exploratory",
        "capital": D(10000),
        "currency": "USDT",
        "started_at": T0,
        "instruments": specs or (spec(),),
        "risk": RiskPolicy(
            require_book=False,
            min_reward_to_risk=D("0.2"),
            entry_gap_rate=D("0.001"),
            stop_gap_rate=D("0.001"),
            max_volatility=D("0.2"),
        ),
        "guard": GuardPolicy(
            stale_after=timedelta(minutes=12),
            max_decision_age=timedelta(minutes=2),
            max_buffer=4,
            reconcile_every=3,
        ),
        "entry": "market",
    }
    return PaperConfig.model_validate(data | update)


OPEN: list[PaperStore] = []  # closed by the autouse fixture of the paper tests


class Clock:
    """Wall clock that follows the data: now is the availability of the last bar given."""

    def __init__(self) -> None:
        self.now = T0

    def __call__(self) -> datetime:
        return self.now


def make_engine(
    path: Path,
    cfg: PaperConfig | None = None,
    fault: Callable[[str], None] | None = None,
    clock: Clock | None = None,
) -> tuple[PaperEngine, Clock]:
    clock = clock or Clock()
    store = PaperStore(path, fault)
    OPEN.append(store)
    engine = PaperEngine(
        cfg or config(),
        store,
        [Dip(StrategyConfig(stop_atr=D("0.5"), target_atr=D("0.8")))],
        now=clock,
    )
    engine.set_connected(True, "synthetic feed")
    return engine, clock


def run_bars(engine: PaperEngine, clock: Clock, indices: range, key: str = BTC) -> list[str]:
    statuses: list[str] = []
    for index in indices:
        item = bar(index)
        clock.now = item.available_at
        statuses.append(engine.ingest(key, item).status)
    return statuses
