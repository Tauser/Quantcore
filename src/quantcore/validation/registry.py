"""Versioned Model Registry (F6.2): research -> candidate -> approved-for-paper, or rejected.

The registry is append-only and hash-chained; a model version is immutable (a change of
parameters is a new version). Statuses mean:

* ``research``: registered, no verdict yet;
* ``candidate``: a validation verdict that is not ``rejected`` and matches the model's
  protocol and parameters;
* ``approved-for-paper``: an ``approved`` verdict on an *observed* dataset with a revealed
  holdout, matching the model. This is permission to run it in simulated paper trading, never
  production or real money;
* ``rejected``: terminal, with a mandatory reason (it can follow any status, so a revoked
  approval stays in the history).

Every entry carries its inputs (dataset, feature, risk and execution versions, protocol),
metrics and limitations; the evidence of a transition is the hash of the verdict.
"""

import hashlib
from collections.abc import Sequence
from datetime import datetime
from pathlib import Path
from typing import Annotated, Literal

from pydantic import BaseModel, ConfigDict, Field

from quantcore.domain.ohlcv import ExactDecimal, UTCTimestamp
from quantcore.optimization.log import append_line, read_lines
from quantcore.optimization.space import Point
from quantcore.risk.contracts import Hash, Text
from quantcore.validation.decision import ValidationVerdict

_Frozen = ConfigDict(frozen=True, extra="forbid", strict=True)
GENESIS = "0" * 64

type Status = Literal["research", "candidate", "rejected", "approved-for-paper"]
ALLOWED: dict[Status, frozenset[Status]] = {
    "research": frozenset({"candidate", "rejected"}),
    "candidate": frozenset({"approved-for-paper", "rejected"}),
    "approved-for-paper": frozenset({"rejected"}),
    "rejected": frozenset(),
}


class RegistryError(ValueError):
    """A registration or transition the registry refuses, or a corrupt registry."""


class ModelInputs(BaseModel):
    model_config = _Frozen

    dataset_manifest_hash: Hash
    dataset_mode: Literal["observed", "reconstructed"]
    feature_version: Text
    risk_policy_fingerprint: Hash
    execution_model_fingerprint: Hash
    protocol_hash: Hash


class ModelVersion(BaseModel):
    model_config = _Frozen

    model_id: Text
    version: Annotated[int, Field(ge=1)]
    strategy_versions: Annotated[tuple[Text, ...], Field(min_length=1)]
    parameters: Point
    inputs: ModelInputs
    metrics: tuple[tuple[Text, ExactDecimal], ...] = ()
    limitations: Annotated[tuple[Text, ...], Field(min_length=1)]
    created_at: UTCTimestamp

    def content_hash(self) -> str:
        return hashlib.sha256(self.model_dump_json().encode()).hexdigest()


class RegistryEvent(BaseModel):
    model_config = _Frozen

    seq: Annotated[int, Field(ge=1)]
    kind: Literal["register", "transition"]
    model_id: Text
    version: Annotated[int, Field(ge=1)]
    status: Status
    at: UTCTimestamp
    reason: Text
    evidence: tuple[Hash, ...] = ()
    model: ModelVersion | None = None
    previous_hash: Text
    event_hash: Text = ""

    def compute_hash(self) -> str:
        body = self.model_copy(update={"event_hash": ""})
        return hashlib.sha256(body.model_dump_json().encode()).hexdigest()


def _matches(model: ModelVersion, verdict: ValidationVerdict) -> None:
    if verdict.verdict_hash != verdict.compute_hash():
        raise RegistryError("the verdict was altered")
    if verdict.protocol_hash != model.inputs.protocol_hash:
        raise RegistryError("the verdict belongs to another protocol")
    if verdict.selected_point != model.parameters:
        raise RegistryError("the verdict validated other parameters than this version's")
    if verdict.dataset_mode != model.inputs.dataset_mode:
        raise RegistryError("the verdict and the model disagree on the dataset mode")


class ModelRegistry:
    def __init__(self, path: Path | None = None) -> None:
        self._path = path
        self.events: list[RegistryEvent] = []
        self._models: dict[tuple[str, int], ModelVersion] = {}
        self._status: dict[tuple[str, int], Status] = {}
        if path is not None:
            for number, text in read_lines(path):
                try:
                    self.events.append(RegistryEvent.model_validate_json(text))
                except ValueError as exc:
                    raise RegistryError(f"registry line {number} is unreadable") from exc
        self._replay()

    def _replay(self) -> None:
        previous = GENESIS
        last_at: datetime | None = None
        self._models, self._status = {}, {}
        for index, event in enumerate(self.events, start=1):
            if (
                event.seq != index
                or event.previous_hash != previous
                or event.event_hash != event.compute_hash()
            ):
                raise RegistryError(f"registry event {index} breaks the chain")
            if last_at is not None and event.at < last_at:
                raise RegistryError(f"registry event {index} goes back in time")
            last_at, previous = event.at, event.event_hash
            key = (event.model_id, event.version)
            if event.kind == "register":
                if (
                    event.model is None
                    or (event.model.model_id, event.model.version) != key
                    or event.evidence != (event.model.content_hash(),)
                    or key in self._models
                    or event.status != "research"
                ):
                    raise RegistryError(f"registry event {index} is not a valid registration")
                self._models[key] = event.model
                self._status[key] = "research"
            else:
                current = self._status.get(key)
                if current is None or event.status not in ALLOWED[current]:
                    raise RegistryError(f"registry event {index} is an illegal transition")
                if event.status in {"candidate", "approved-for-paper"} and len(event.evidence) != 1:
                    raise RegistryError(f"registry event {index} lacks its verdict evidence")
                self._status[key] = event.status

    def _append(self, event: RegistryEvent) -> RegistryEvent:
        sealed = event.model_copy(update={"event_hash": event.compute_hash()})
        self.events.append(sealed)
        try:
            self._replay()
        except RegistryError:
            self.events.pop()
            self._replay()
            raise
        if self._path is not None:
            try:
                append_line(self._path, sealed.model_dump_json())
            except OSError:
                self.events.pop()
                self._replay()
                raise
        return sealed

    def _tip(self) -> str:
        return self.events[-1].event_hash if self.events else GENESIS

    def _guard_time(self, at: datetime) -> None:
        if self.events and at < self.events[-1].at:
            raise RegistryError("events are recorded in time order")

    def register(self, model: ModelVersion, at: datetime, reason: str) -> RegistryEvent:
        self._guard_time(at)
        known = [v for (m, v) in self._models if m == model.model_id]
        expected = max(known, default=0) + 1
        if model.version != expected:
            raise RegistryError(f"{model.model_id} has to register version {expected}")
        return self._append(
            RegistryEvent(
                seq=len(self.events) + 1,
                kind="register",
                model_id=model.model_id,
                version=model.version,
                status="research",
                at=at,
                reason=reason,
                evidence=(model.content_hash(),),
                model=model,
                previous_hash=self._tip(),
            )
        )

    def status(self, model_id: str, version: int) -> Status:
        try:
            return self._status[(model_id, version)]
        except KeyError as exc:
            raise RegistryError(f"{model_id} v{version} is not registered") from exc

    def model(self, model_id: str, version: int) -> ModelVersion:
        self.status(model_id, version)
        return self._models[(model_id, version)]

    def history(self, model_id: str, version: int) -> tuple[RegistryEvent, ...]:
        return tuple(e for e in self.events if (e.model_id, e.version) == (model_id, version))

    def with_status(self, status: Status) -> Sequence[tuple[str, int]]:
        return sorted(k for k, v in self._status.items() if v == status)

    def transition(
        self,
        model_id: str,
        version: int,
        to: Status,
        at: datetime,
        reason: str,
        verdict: ValidationVerdict | None = None,
    ) -> RegistryEvent:
        self._guard_time(at)
        current = self.status(model_id, version)
        if to not in ALLOWED[current]:
            raise RegistryError(f"{current} -> {to} is not allowed")
        model = self._models[(model_id, version)]
        if verdict is not None:
            _matches(model, verdict)
        if to == "candidate":
            if verdict is None or verdict.verdict == "rejected":
                raise RegistryError("a candidate needs a verdict that is not 'rejected'")
        elif to == "approved-for-paper":
            if verdict is None or verdict.verdict != "approved":
                raise RegistryError("approval for paper needs an 'approved' verdict")
            if model.inputs.dataset_mode != "observed" or verdict.holdout_digest is None:
                raise RegistryError("approval needs an observed dataset and a revealed holdout")
        return self._append(
            RegistryEvent(
                seq=len(self.events) + 1,
                kind="transition",
                model_id=model_id,
                version=version,
                status=to,
                at=at,
                reason=reason,
                evidence=(verdict.verdict_hash,) if verdict else (),
                previous_hash=self._tip(),
            )
        )

    def verify(self) -> None:
        self._replay()
