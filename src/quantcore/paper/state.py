"""Checkpoint model of a paper account (F7.1).

The checkpoint is everything needed to continue: ledger, simulator, breaker and the
bookkeeping of what was already processed. It holds no market data. The recent bars a
strategy reads are rebuilt from the feed on restart (``PaperEngine.seed``).
"""

from typing import Annotated

from pydantic import BaseModel, ConfigDict, Field

from quantcore.domain.ohlcv import UTCTimestamp
from quantcore.execution.ledger import LedgerSnapshot
from quantcore.execution.simulator import SimulatorSnapshot
from quantcore.paper.config import Label
from quantcore.risk.breaker import BreakerState
from quantcore.risk.contracts import Hash, Text

_Frozen = ConfigDict(frozen=True, extra="forbid", strict=True)


class PaperState(BaseModel):
    model_config = _Frozen

    config_fingerprint: Hash
    label: Label
    ledger: LedgerSnapshot
    simulator: SimulatorSnapshot
    breaker: BreakerState
    last_open: tuple[tuple[Text, UTCTimestamp], ...]
    last_hash: tuple[tuple[Text, Hash], ...]
    blocked: tuple[tuple[Text, Text], ...]
    halted: Text | None
    units: Annotated[int, Field(ge=0)]
    since_reconcile: Annotated[int, Field(ge=0)]
    unobserved_bars: Annotated[int, Field(ge=0)] = 0
