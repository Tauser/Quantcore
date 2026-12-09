"""Configuration of one simulated paper account (F7.1).

A paper account is a virtual ledger fed by real-time candles. It holds no credential and
knows no endpoint that accepts orders: nothing in this package can reach a venue. The
capital is fictional and every limit is explicit, so the whole account is described by
one fingerprint, which a restart must match before it touches the saved state.
"""

import hashlib
from datetime import timedelta
from typing import Annotated, Literal, Self

from pydantic import BaseModel, ConfigDict, Field, model_validator

from quantcore.domain.ohlcv import UTCTimestamp
from quantcore.execution.model import ExecutionModel
from quantcore.risk.contracts import InstrumentSpec, Positive, RiskPolicy, Text

_Frozen = ConfigDict(frozen=True, extra="forbid", strict=True)

type Label = Literal["registry_approved", "exploratory"]
type EntryStyle = Literal["limit", "market"]


class GuardPolicy(BaseModel):
    """When incoming data is trustworthy enough to take a new decision.

    ``stale_after`` bounds the age of the newest bar of any traded series; a bar older
    than ``max_decision_age`` at decision time never opens a position (a catch-up bar is
    processed for its fills only). ``max_buffer`` bounds the bars held while a gap waits
    to be filled; a larger gap halts the series instead of guessing.
    """

    model_config = _Frozen

    stale_after: Annotated[timedelta, Field(gt=timedelta(0))] = timedelta(minutes=12)
    max_decision_age: Annotated[timedelta, Field(gt=timedelta(0))] = timedelta(minutes=2)
    max_buffer: Annotated[int, Field(ge=1, le=10_000)] = 12
    reconcile_every: Annotated[int, Field(ge=1)] = 12


class PaperConfig(BaseModel):
    """Capital, instruments, premises and limits of a simulated account."""

    model_config = _Frozen

    account_id: Text
    mode: Literal["paper"] = "paper"
    label: Label
    capital: Positive
    currency: Text
    started_at: UTCTimestamp
    timeframe: Text = "5m"
    step: Annotated[timedelta, Field(gt=timedelta(0))] = timedelta(minutes=5)
    instruments: Annotated[tuple[InstrumentSpec, ...], Field(min_length=1)]
    model: ExecutionModel = ExecutionModel()
    risk: RiskPolicy = RiskPolicy()
    guard: GuardPolicy = GuardPolicy()
    entry: EntryStyle = "limit"
    window: Annotated[int, Field(ge=2, le=5_000)] = 200
    volatility_returns: Annotated[int, Field(ge=2, le=1_000)] = 48

    @model_validator(mode="after")
    def validate_config(self) -> Self:
        keys = [spec.key for spec in self.instruments]
        if len(set(keys)) != len(keys):
            raise ValueError("one spec per instrument")
        if self.guard.stale_after <= self.step:
            raise ValueError("a series is stale only after more than one step")
        if self.guard.max_decision_age >= self.step:
            raise ValueError("a decision older than one step acts on a bar already replaced")
        return self

    def fingerprint(self) -> str:
        return hashlib.sha256(self.model_dump_json().encode()).hexdigest()

    @property
    def keys(self) -> tuple[str, ...]:
        return tuple(sorted(spec.key for spec in self.instruments))
