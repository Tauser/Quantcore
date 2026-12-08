"""Experiment manifest, reproducible report and comparisons (F5.3).

The manifest fixes, before any metric is read, everything a result depends on: the
versions of the strategies, risk policy, features, execution model and dataset, the
parameters, window, universe, benchmarks, breakdowns (and the regime vocabulary), the
performance spec and the seed. A report carries the manifest, a digest of the inputs and
a hash of itself; running the same manifest on the same inputs gives the same hash.

A report **never approves** a strategy and never presents a simulated figure as real
performance: ``approval`` is always ``not_assessed`` and the claim is fixed in the
manifest. Every declared group of a breakdown is reported, including the empty ones, so
nothing is chosen after the fact; ``comparisons`` counts what was looked at.
"""

import hashlib
from collections.abc import Mapping
from dataclasses import dataclass, field
from datetime import UTC, datetime
from decimal import Decimal
from typing import Annotated, Literal, Self

from pydantic import BaseModel, ConfigDict, Field, model_validator

from quantcore.domain.ohlcv import ExactDecimal, UTCTimestamp
from quantcore.execution.model import ExecutionModel
from quantcore.execution.orders import Fill
from quantcore.performance import benchmark as bench
from quantcore.performance.bootstrap import bootstrap_interval
from quantcore.performance.contracts import (
    BarExtreme,
    EquityPoint,
    FundingFlow,
    Interval,
    Metric,
    PerformanceSpec,
    Trade,
)
from quantcore.performance.metrics import (
    activity_metrics,
    budget_metrics,
    equity_metrics,
    gross_equity_points,
    mean,
    period_returns,
    sharpe_ratio,
    trade_metrics,
)
from quantcore.performance.trades import build_trades
from quantcore.risk.contracts import Hash, Positive, Text

REPORT_VERSION = "1"
CLAIM = "simulated-research-result-not-real-performance"
UNLABELED = "unlabeled"
type BenchmarkName = Literal["buy_and_hold", "cash", "exposure_matched"]
BENCHMARKS: tuple[BenchmarkName, ...] = ("buy_and_hold", "cash", "exposure_matched")
_Frozen = ConfigDict(frozen=True, extra="forbid", strict=True)


class ExperimentError(ValueError):
    """The inputs do not match the manifest that declared them."""


class ExperimentManifest(BaseModel):
    """Everything an experiment depends on, declared before the metrics are computed."""

    model_config = _Frozen

    version: Literal["1"] = "1"
    name: Text
    purpose: Literal["research"] = "research"
    claim: Literal["simulated-research-result-not-real-performance"] = (
        "simulated-research-result-not-real-performance"
    )
    dataset_mode: Literal["observed", "reconstructed"]
    dataset_manifest_hash: Hash
    strategy_versions: Annotated[tuple[Text, ...], Field(min_length=1)]
    risk_policy_fingerprint: Hash
    feature_version: Text
    execution_model_fingerprint: Hash
    parameters: tuple[tuple[Text, Text], ...] = ()
    universe: Annotated[tuple[Text, ...], Field(min_length=1)]
    window_start: UTCTimestamp
    window_end: UTCTimestamp
    initial_cash: Positive
    benchmarks: tuple[BenchmarkName, ...] = BENCHMARKS
    regime_vocabulary: tuple[Text, ...] = ()
    regime_rule: Text | None = None
    spec: PerformanceSpec = PerformanceSpec()

    @model_validator(mode="after")
    def validate_manifest(self) -> Self:
        if not self.window_start < self.window_end:
            raise ValueError("the window must have a positive length")
        if tuple(sorted(set(self.universe))) != tuple(sorted(self.universe)):
            raise ValueError("the universe has no duplicates")
        if len(set(self.regime_vocabulary)) != len(self.regime_vocabulary):
            raise ValueError("the regime vocabulary has no duplicates")
        if UNLABELED in self.regime_vocabulary:
            raise ValueError(f"'{UNLABELED}' is reserved")
        if bool(self.regime_vocabulary) != (self.regime_rule is not None):
            raise ValueError("regimes need both a vocabulary and the rule that labels them")
        if len(set(self.benchmarks)) != len(self.benchmarks):
            raise ValueError("benchmarks are unique")
        if tuple(sorted(set(self.parameters))) != tuple(sorted(self.parameters)):
            raise ValueError("parameters are sorted and unique")
        return self

    def manifest_id(self) -> str:
        return hashlib.sha256(self.model_dump_json().encode()).hexdigest()


@dataclass(frozen=True)
class ExperimentInputs:
    """Outputs of a simulated run: the equity curve, the fills and the marks.

    ``marks[key][i]`` is the mark of ``key`` at ``points[i].as_of`` (what the ledger was
    valued at). ``regimes`` maps a trade id (``<key>#<n>``) to the label assigned from
    information known at its entry.
    """

    points: tuple[EquityPoint, ...]
    fills: tuple[Fill, ...]
    marks: Mapping[str, tuple[Decimal, ...]]
    funding: tuple[FundingFlow, ...] = ()
    bars: Mapping[str, tuple[BarExtreme, ...]] = field(default_factory=dict)
    regimes: Mapping[str, str] = field(default_factory=dict)
    budgets: Mapping[str, Decimal] = field(default_factory=dict)

    def digest(self) -> str:
        parts: list[str] = []
        parts += [f"p|{p.as_of.isoformat()}|{p.equity}|{p.gross}" for p in self.points]
        parts += [
            f"f|{f.fill_id}|{f.key}|{f.side}|{f.quantity}|{f.price}|{f.reference_price}|{f.fee}"
            f"|{f.liquidity}|{f.bar_open_at.isoformat()}|{f.filled_at.isoformat()}"
            f"|{f.known_at.isoformat()}"
            for f in self.fills
        ]
        parts += [f"m|{k}|{','.join(str(v) for v in self.marks[k])}" for k in sorted(self.marks)]
        parts += [f"u|{x.key}|{x.at.isoformat()}|{x.amount}" for x in self.funding]
        parts += [
            f"b|{k}|{b.open_at.isoformat()}|{b.end_at.isoformat()}|{b.high}|{b.low}"
            for k in sorted(self.bars)
            for b in self.bars[k]
        ]
        parts += [f"r|{k}|{v}" for k, v in sorted(self.regimes.items())]
        parts += [f"k|{k}|{v}" for k, v in sorted(self.budgets.items())]
        return hashlib.sha256("\n".join(parts).encode()).hexdigest()


class GroupResult(BaseModel):
    """Trade metrics of one pre-declared group (a side, or a regime label)."""

    model_config = _Frozen

    dimension: Literal["side", "regime"]
    group: Text
    trades: int
    metrics: tuple[Metric, ...]


class BenchmarkResult(BaseModel):
    model_config = _Frozen

    name: BenchmarkName
    description: Text
    metrics: tuple[Metric, ...]
    comparison: tuple[Metric, ...]
    excess_interval: Interval


class ExperimentReport(BaseModel):
    model_config = _Frozen

    version: Literal["1"] = "1"
    manifest: ExperimentManifest
    manifest_id: Hash
    inputs_digest: Hash
    approval: Literal["not_assessed"] = "not_assessed"
    equity: tuple[Metric, ...]
    trades: tuple[Metric, ...]
    activity: tuple[Metric, ...]
    risk_budget: tuple[Metric, ...]
    intervals: tuple[Interval, ...]
    benchmarks: tuple[BenchmarkResult, ...]
    groups: tuple[GroupResult, ...]
    comparisons: Annotated[int, Field(ge=0)]
    open_positions: tuple[Text, ...]
    unassigned_funding: ExactDecimal
    decomposition_residual: ExactDecimal
    caveats: tuple[Text, ...]
    generated_for: UTCTimestamp
    report_hash: Text = ""

    def compute_hash(self) -> str:
        return hashlib.sha256(
            self.model_copy(update={"report_hash": ""}).model_dump_json().encode()
        ).hexdigest()

    def metric(self, name: str) -> Metric:
        for table in (self.equity, self.trades, self.activity, self.risk_budget):
            for item in table:
                if item.name == name:
                    return item
        raise KeyError(name)


def _validate(
    manifest: ExperimentManifest, inputs: ExperimentInputs, model: ExecutionModel
) -> None:
    if model.fingerprint() != manifest.execution_model_fingerprint:
        raise ExperimentError("the execution model is not the one the manifest declares")
    points = inputs.points
    if len(points) < 2:
        raise ExperimentError("an experiment needs at least two equity samples")
    if points[0].as_of != manifest.window_start or points[-1].as_of != manifest.window_end:
        raise ExperimentError("the equity series does not span the declared window")
    if points[0].equity != manifest.initial_cash:
        raise ExperimentError("the first equity sample is not the declared initial cash")
    universe = set(manifest.universe)
    if set(inputs.marks) != universe:
        raise ExperimentError("marks must cover exactly the declared universe")
    for fill in inputs.fills:
        if fill.key not in universe:
            raise ExperimentError(f"fill {fill.fill_id} is outside the declared universe")
        if fill.known_at > manifest.window_end:
            raise ExperimentError(f"fill {fill.fill_id} is known after the window ends")
    for flow in inputs.funding:
        if flow.key not in universe:
            raise ExperimentError("funding outside the declared universe")
    allowed = set(manifest.regime_vocabulary)
    for trade_id in inputs.budgets:
        if trade_id.split("#")[0] not in universe:
            raise ExperimentError(f"budget of {trade_id} is outside the declared universe")
    for trade_id, label in inputs.regimes.items():
        if label not in allowed:
            raise ExperimentError(f"regime '{label}' of {trade_id} is not in the vocabulary")
    if inputs.regimes and not allowed:
        raise ExperimentError("regime labels were given without a declared vocabulary")


def _group(
    dimension: Literal["side", "regime"],
    name: str,
    trades: list[Trade],
    manifest: ExperimentManifest,
) -> GroupResult:
    keep = {"closed_trades", "hit_rate", "profit_factor", "expectancy", "net_pnl"}
    metrics = tuple(m for m in trade_metrics(trades, manifest.spec) if m.name in keep)
    return GroupResult(
        dimension=dimension,
        group=name,
        trades=len(trades),
        metrics=metrics,
    )


def run_experiment(
    manifest: ExperimentManifest,
    inputs: ExperimentInputs,
    model: ExecutionModel,
    *,
    generated_for: datetime | None = None,
) -> ExperimentReport:
    """Compute the report; pure in (manifest, inputs, model), so it is reproducible.

    ``generated_for`` defaults to the window end: no wall clock enters the hash.
    """

    _validate(manifest, inputs, model)
    spec = manifest.spec
    points = inputs.points
    returns = period_returns(points, spec)
    book = build_trades(inputs.fills, funding=inputs.funding, bars=inputs.bars)
    known_ids = {t.trade_id for t in book.trades}
    for trade_id in (*inputs.regimes, *inputs.budgets):
        if trade_id not in known_ids:
            raise ExperimentError(f"{trade_id} is not a closed trade of these fills")
    gross = gross_equity_points(points, inputs.fills)
    equity = equity_metrics(points, spec, gross_points=gross)
    trade_table = trade_metrics(book.trades, spec)
    activity = activity_metrics(points, inputs.fills, spec)
    budget = budget_metrics(book.trades, inputs.budgets)

    intervals: list[Interval] = [
        bootstrap_interval(
            "mean_return_per_period",
            returns,
            lambda v: mean(v),
            spec,
            method="stationary",
            minimum=spec.min_returns,
        ),
        bootstrap_interval(
            "sharpe_per_period",
            returns,
            lambda v: sharpe_ratio(v, spec),
            spec,
            method="stationary",
            minimum=spec.min_returns,
        ),
        bootstrap_interval(
            "expectancy",
            [t.net_pnl for t in book.trades],
            lambda v: mean(v),
            spec,
            method="iid",
            minimum=spec.min_trades,
        ),
        bootstrap_interval(
            "hit_rate",
            [Decimal(1) if t.net_pnl > 0 else Decimal(0) for t in book.trades],
            lambda v: mean(v),
            spec,
            method="iid",
            minimum=spec.min_trades,
        ),
    ]

    times = [p.as_of for p in points]
    hold = bench.buy_and_hold(times, dict(inputs.marks), model, manifest.initial_cash)
    exposure = next(m.value for m in equity if m.name == "mean_gross_exposure")
    assert exposure is not None
    curves = {
        "buy_and_hold": (
            hold,
            "equal weight over the declared universe, bought at the first mark with the "
            "model's costs, marked not liquidated",
        ),
        "cash": (bench.cash_only(times, manifest.initial_cash, spec), "cash at the risk-free rate"),
        "exposure_matched": (
            bench.exposure_matched(hold, min(exposure, Decimal(1)), spec),
            "ex post, descriptive: buy-and-hold scaled to the strategy's mean exposure "
            "(capped at 1), the rest in cash; not a tradable alternative",
        ),
    }
    results: list[BenchmarkResult] = []
    for name in manifest.benchmarks:
        curve, description = curves[name]
        comparison, interval = bench.compare(points, curve, spec, name=name)
        results.append(
            BenchmarkResult(
                name=name,
                description=description,
                metrics=equity_metrics(curve, spec),
                comparison=comparison,
                excess_interval=interval,
            )
        )

    groups: list[GroupResult] = []
    for side in ("long", "short"):
        groups.append(_group("side", side, [t for t in book.trades if t.side == side], manifest))
    if manifest.regime_vocabulary:
        for label in (*manifest.regime_vocabulary, UNLABELED):
            members = [t for t in book.trades if inputs.regimes.get(t.trade_id, UNLABELED) == label]
            groups.append(_group("regime", label, members, manifest))

    residual = sum(
        (t.gross_pnl - t.slippage - t.fees + t.funding - t.net_pnl for t in book.trades),
        Decimal(0),
    )
    caveats = [
        "Simulated result of a research run; it is not real performance and not a forecast.",
        "No approval is given: a return alone never approves a strategy.",
        "Closed-trade statistics ignore positions still open at the end of the window.",
        "Trade intervals resample trades as independent; overlapping trades are not.",
        f"{len(groups)} pre-declared group(s) and {len(manifest.benchmarks)} benchmark(s) were "
        "compared without multiple-comparison correction.",
    ]
    if manifest.dataset_mode == "reconstructed":
        caveats.append(
            "Reconstructed dataset: its premise is declared and it is never confirmatory."
        )
    if len(returns) < spec.min_returns:
        caveats.append(f"Fewer than {spec.min_returns} return periods: small sample.")
    if len(book.trades) < spec.min_trades:
        caveats.append(f"Fewer than {spec.min_trades} closed trades: small sample.")
    if points[-1].as_of - points[0].as_of < spec.min_annualization_window:
        caveats.append(
            "Window shorter than the annualization minimum: annualized figures undefined."
        )
    if book.open_positions:
        caveats.append(f"Positions open at the end: {', '.join(book.open_positions)}.")

    report = ExperimentReport(
        manifest=manifest,
        manifest_id=manifest.manifest_id(),
        inputs_digest=inputs.digest(),
        equity=equity,
        trades=trade_table,
        activity=activity,
        risk_budget=budget,
        intervals=tuple(intervals),
        benchmarks=tuple(results),
        groups=tuple(groups),
        comparisons=len(groups) + len(results),
        open_positions=book.open_positions,
        unassigned_funding=book.unassigned_funding,
        decomposition_residual=residual,
        caveats=tuple(caveats),
        generated_for=generated_for or manifest.window_end.astimezone(UTC),
    )
    return report.model_copy(update={"report_hash": report.compute_hash()})


def reproduces(report: ExperimentReport, inputs: ExperimentInputs, model: ExecutionModel) -> bool:
    """Whether recomputing from the manifest and inputs gives exactly this report."""

    if report.report_hash != report.compute_hash():
        return False
    again = run_experiment(report.manifest, inputs, model, generated_for=report.generated_for)
    return again.report_hash == report.report_hash


class MetricDelta(BaseModel):
    model_config = _Frozen

    name: Text
    left: ExactDecimal
    right: ExactDecimal
    delta: ExactDecimal


class ReportComparison(BaseModel):
    """Two reports side by side; ``comparable`` is false when their bases differ."""

    model_config = _Frozen

    comparable: bool
    reasons: tuple[Text, ...]
    deltas: tuple[MetricDelta, ...]
    note: Text = "A difference is not an improvement: it carries no approval."


def compare_reports(left: ExperimentReport, right: ExperimentReport) -> ReportComparison:
    """Metric differences, only between reports on the same dataset, window and base."""

    a, b = left.manifest, right.manifest
    reasons = [
        label
        for label, same in (
            ("dataset", a.dataset_manifest_hash == b.dataset_manifest_hash),
            ("dataset mode", a.dataset_mode == b.dataset_mode),
            ("universe", a.universe == b.universe),
            ("window", (a.window_start, a.window_end) == (b.window_start, b.window_end)),
            ("initial cash", a.initial_cash == b.initial_cash),
            ("performance spec", a.spec == b.spec),
            ("execution model", a.execution_model_fingerprint == b.execution_model_fingerprint),
        )
        if not same
    ]
    deltas: list[MetricDelta] = []
    if not reasons or reasons == ["execution model"]:
        for table_a, table_b in (
            (left.equity, right.equity),
            (left.trades, right.trades),
            (left.activity, right.activity),
        ):
            other = {m.name: m for m in table_b}
            for metric in table_a:
                twin = other.get(metric.name)
                if twin and metric.value is not None and twin.value is not None:
                    deltas.append(
                        MetricDelta(
                            name=metric.name,
                            left=metric.value,
                            right=twin.value,
                            delta=twin.value - metric.value,
                        )
                    )
    comparable = not reasons or reasons == ["execution model"]
    shown = tuple(f"differs: {r}" for r in reasons)
    if reasons == ["execution model"]:
        shown = ("execution model differs on purpose: a cost sensitivity, not a like-for-like run",)
    return ReportComparison(comparable=comparable, reasons=shown, deltas=tuple(deltas))


def undefined_metrics(report: ExperimentReport) -> tuple[str, ...]:
    """Names of the metrics a report could not define, with their reason."""

    out: list[str] = []
    for table in (report.equity, report.trades, report.activity, report.risk_budget):
        out += [f"{m.name}: {m.undefined_reason}" for m in table if m.value is None]
    return tuple(out)
