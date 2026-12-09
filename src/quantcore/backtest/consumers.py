"""Consumption interface of the causal replay for Strategy, Risk and Feature (05.1).

A consumer is called once per cutoff with a view bound to that instant and returns
validated contract objects. Outputs of a reconstructed replay inherit its label only
through ``ReplayRun.knowledge``: evidence stamped ``known_at`` here must not be
persisted into an evidence store as if observed. A checkpoint restores the replay,
not consumer state (breaker, portfolio) nor the runner digest of earlier cutoffs.
The runner hashes every output with its cutoff, so two runs over the same dataset
and configuration can be compared byte for byte. The adapters here only wire
existing engines; they do not simulate execution (05.2).
"""

import hashlib
from collections.abc import Callable, Iterable, Mapping, Sequence
from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Protocol

from pydantic import BaseModel

from quantcore.backtest.dataset import SeriesRef
from quantcore.backtest.replay import Replay, ReplayError, ReplayView
from quantcore.intelligence.evidence import MarketEvidence
from quantcore.intelligence.fusion import AssetAssessment
from quantcore.quantitative.contracts import MetricParameters, SeriesId
from quantcore.quantitative.feature_engine import FeatureEngine, FeatureSnapshot
from quantcore.quantitative.indicator_types import IndicatorBar
from quantcore.risk.decision import RiskDecision
from quantcore.risk.engine import RiskRequest
from quantcore.risk.engine import evaluate as evaluate_risk
from quantcore.strategy.contracts import StrategyDecision
from quantcore.strategy.engine import Strategy, StrategyContext

type EvidenceFn = Callable[
    [tuple[IndicatorBar, ...], SeriesId, timedelta, datetime], Iterable[MarketEvidence]
]
type FusionFn = Callable[[SeriesRef, tuple[MarketEvidence, ...], "BarView"], AssetAssessment | None]
type RequestFn = Callable[[StrategyDecision, ReplayView], RiskRequest | None]


class BarView(Protocol):
    """What a strategy step reads: the cutoff and the bars known at it.

    ``ReplayView`` is one implementation; the paper engine's live view is another, so
    the same ``StrategyStep`` serves a replay and a real-time run.
    """

    as_of: datetime

    def bars(self, series: SeriesRef, window: int | None = None) -> tuple[IndicatorBar, ...]: ...

    def aggregate(
        self, series: SeriesRef, step: timedelta, window: int | None = None
    ) -> tuple[IndicatorBar, ...]: ...


class Consumer(Protocol):
    def __call__(self, view: ReplayView) -> Sequence[BaseModel]: ...


@dataclass(frozen=True, slots=True)
class CutoffOutput:
    as_of: datetime
    outputs: tuple[BaseModel, ...]


@dataclass(frozen=True, slots=True)
class ReplayRun:
    manifest_hash: str
    config_fingerprint: str
    knowledge: str
    results: tuple[CutoffOutput, ...]
    fingerprint: str


def run_cutoffs(replay: Replay, cutoffs: Iterable[datetime], consumer: Consumer) -> ReplayRun:
    """Advance to each cutoff in order and collect what the consumer decides there."""

    digest = hashlib.sha256(
        f"{replay.manifest_hash}:{replay.config.fingerprint()}:{replay.knowledge}".encode()
    )
    results: list[CutoffOutput] = []
    previous: datetime | None = None
    for cutoff in cutoffs:
        if previous is not None and cutoff <= previous:
            raise ReplayError("cutoffs must be strictly increasing")
        previous = cutoff
        replay.advance_to(cutoff)
        view = replay.view()
        outputs = tuple(consumer(view))
        for output in outputs:
            if not isinstance(output, BaseModel):
                raise TypeError("replay consumers return validated contract models")
            digest.update(view.as_of.isoformat().encode())
            digest.update(type(output).__name__.encode())
            digest.update(output.model_dump_json().encode())
        results.append(CutoffOutput(view.as_of, outputs))
    return ReplayRun(
        replay.manifest_hash,
        replay.config.fingerprint(),
        replay.knowledge,
        tuple(results),
        digest.hexdigest(),
    )


def _known(items: Iterable[MarketEvidence], as_of: datetime) -> tuple[MarketEvidence, ...]:
    """Stamp evidence computed in the replay as known at the cutoff; refuse the future."""

    stamped = []
    for item in items:
        if item.as_of > as_of or (item.known_at is not None and item.known_at > as_of):
            raise ReplayError("evidence computed in the replay is later than the cutoff")
        if item.known_at is None:
            item = MarketEvidence.model_validate(item.model_dump() | {"known_at": as_of})
        stamped.append(item)
    return tuple(stamped)


class StrategyStep:
    """Evaluate strategies on every mapped series with the bars known at the cutoff.

    ``step`` (optional) aggregates the series into complete larger candles first.
    Evidence comes from ``evidence`` computed on the same visible bars and is stamped
    ``known_at`` = cutoff; fusion, when given, sees only that evidence.
    """

    def __init__(
        self,
        strategies: Sequence[Strategy],
        series: Mapping[SeriesRef, SeriesId],
        *,
        window: int,
        step: timedelta | None = None,
        evidence: EvidenceFn | None = None,
        fusion: FusionFn | None = None,
        assets: Mapping[SeriesRef, str] | None = None,
    ) -> None:
        if not strategies or not series or window < 1:
            raise ValueError("strategies, series and a positive window are required")
        if fusion is not None and (assets is None or set(assets) != set(series)):
            raise ValueError("fusion needs the asset of every series")
        self.strategies = tuple(strategies)
        self.series = dict(series)
        self.window = window
        self.step = step
        self.evidence = evidence
        self.fusion = fusion
        self.assets = dict(assets or {})

    def decisions(self, view: BarView) -> tuple[StrategyDecision, ...]:
        decisions: list[StrategyDecision] = []
        for ref in sorted(self.series, key=lambda item: item.key):
            step = self.step or ref.step
            bars = (
                view.bars(ref, self.window)
                if step == ref.step
                else view.aggregate(ref, step, self.window)
            )
            identity = self.series[ref]
            evidence = (
                _known(self.evidence(bars, identity, step, view.as_of), view.as_of)
                if self.evidence is not None and bars
                else ()
            )
            fusion = self.fusion(ref, evidence, view) if self.fusion is not None else None
            context = StrategyContext(
                series=identity,
                step=step,
                as_of=view.as_of,
                bars=bars,
                evidence=evidence,
                fusion=fusion,
                asset=self.assets.get(ref),
            )
            decisions.extend(strategy.evaluate(context) for strategy in self.strategies)
        return tuple(decisions)

    def __call__(self, view: ReplayView) -> Sequence[BaseModel]:
        return self.decisions(view)


class DecisionPipeline:
    """Strategy decisions followed by the Risk Engine on each signal.

    ``request`` builds the risk request from the decision and the view (portfolio,
    market snapshot, breaker); returning ``None`` skips risk for that decision.
    """

    def __init__(self, strategy: StrategyStep, request: RequestFn | None = None) -> None:
        self.strategy = strategy
        self.request = request

    def __call__(self, view: ReplayView) -> Sequence[BaseModel]:
        outputs: list[BaseModel] = []
        for decision in self.strategy.decisions(view):
            outputs.append(decision)
            if self.request is None or decision.status != "signal":
                continue
            request = self.request(decision, view)
            if request is None:
                continue
            if request.as_of > view.as_of:
                raise ReplayError("risk request is later than the cutoff")
            risk: RiskDecision = evaluate_risk(request)
            outputs.append(risk)
        return tuple(outputs)


class FeatureStep:
    """Feature snapshots over the complete revision set known at the cutoff."""

    def __init__(
        self,
        engine: FeatureEngine,
        series: Mapping[SeriesRef, SeriesId],
        *,
        parameters: MetricParameters,
        metrics: tuple[str, ...],
    ) -> None:
        if parameters.step <= timedelta(0):
            raise ValueError("feature step must be positive")
        self.engine = engine
        self.series = dict(series)
        self.parameters = parameters
        self.metrics = metrics

    def __call__(self, view: ReplayView) -> Sequence[BaseModel]:
        snapshots: list[FeatureSnapshot] = []
        for ref in sorted(self.series, key=lambda item: item.key):
            if self.parameters.step != ref.step:
                raise ValueError("feature step must equal the series step")
            samples = view.samples(ref, "close", self.parameters.window_size + 1)
            if not samples:
                continue
            # The window ends at the last grid instant closed by the cutoff, so a late or
            # missing terminal candle is reported as unavailable instead of shifted.
            step = self.parameters.step
            end = view.as_of - (view.as_of - view.anchor) % step
            snapshots.append(
                self.engine.snapshot(
                    series=self.series[ref],
                    samples=samples,
                    as_of=view.as_of,
                    window_end=end,
                    parameters=self.parameters,
                    metrics=self.metrics,
                    complete_revision_set=True,
                )
            )
        return tuple(snapshots)
