"""Monitoring, reports and local alerts of a paper account (F7.2).

Everything here reads the account's own journal and status; it adds no state. Figures come
from the Performance Engine, so a paper curve is judged by the same definitions as a
backtest. A paper result is a *simulated* result under the declared execution model: it is
never reported as real, no report approves a strategy, and a sample too small to say
anything is labelled so instead of being ranked.
"""

import json
from collections import Counter
from collections.abc import Mapping, Sequence
from datetime import datetime
from decimal import Decimal
from pathlib import Path
from typing import Annotated, Literal

from pydantic import BaseModel, ConfigDict, Field

from quantcore.domain.ohlcv import ExactDecimal, UTCTimestamp
from quantcore.execution.orders import Fill
from quantcore.paper.config import PaperConfig
from quantcore.paper.store import PaperStore, StoredEvent
from quantcore.performance.contracts import EquityPoint, Metric, PerformanceSpec
from quantcore.performance.metrics import (
    SeriesError,
    activity_metrics,
    equity_metrics,
    trade_metrics,
)
from quantcore.performance.trades import TradeError, build_trades

_Frozen = ConfigDict(frozen=True, extra="forbid", strict=True)
NOTE = "simulated paper result under a declared execution model; not real, not an approval"

type Assessment = Literal["no_activity", "inconclusive", "observed"]
type Level = Literal["info", "warning", "critical"]


class Alert(BaseModel):
    model_config = _Frozen

    level: Level
    code: str
    message: str
    account_id: str
    at: UTCTimestamp


class Coverage(BaseModel):
    model_config = _Frozen

    first_bar: UTCTimestamp | None
    last_bar: UTCTimestamp | None
    bars_applied: int
    bars_expected: int
    decided_bars: int
    blocked_bars: int
    blocked_reasons: dict[str, int]
    series_gaps_accepted: int


class Activity(BaseModel):
    model_config = _Frozen

    signals: int
    risk_outcomes: dict[str, int]
    risk_reasons: dict[str, int]
    skipped: dict[str, int]
    orders: int
    fills: int
    fees: ExactDecimal
    slippage: ExactDecimal


class AccountReport(BaseModel):
    model_config = _Frozen

    note: str = NOTE
    account_id: str
    label: str
    config_fingerprint: str
    assessment: Assessment
    assessment_reason: str
    coverage: Coverage
    activity: Activity
    equity_metrics: tuple[Metric, ...]
    trade_metrics: tuple[Metric, ...]
    activity_metrics: tuple[Metric, ...]
    curve_points: int
    curve_note: str | None
    open_positions: tuple[str, ...]
    alerts: tuple[Alert, ...]


def _payloads(events: Sequence[StoredEvent]) -> list[dict[str, object]]:
    return [e.payload for e in events]


def equity_curve(
    applied: Sequence[StoredEvent], config: PaperConfig, key: str
) -> tuple[list[EquityPoint], str | None]:
    """Equity at the close of each bar of ``key``: the last unbroken run, one step apart."""

    points: list[EquityPoint] = []
    note: str | None = None
    for event in applied:
        payload = event.payload
        if payload["key"] != key:
            continue
        opened = datetime.fromisoformat(str(payload["open_at"]))
        point = EquityPoint(
            as_of=opened + config.step,
            equity=Decimal(str(payload["equity"])),
            gross=Decimal(str(payload["gross"])),
        )
        if points and point.as_of - points[-1].as_of != config.step:
            points, note = [], "the curve was restarted after a gap in the reference series"
        points.append(point)
    return points, note


def build_report(
    store: PaperStore,
    config: PaperConfig,
    spec: PerformanceSpec,
    status: Mapping[str, object],
    *,
    reference_key: str | None = None,
) -> AccountReport:
    """The account as the journal tells it, with the Performance Engine's figures."""

    key = reference_key or config.keys[0]
    every = list(store.events("bar_applied"))
    applied = [e for e in every if e.payload["key"] == key]
    risks = _payloads(store.events("risk"))
    fills = [Fill.model_validate_json(json.dumps(p)) for p in _payloads(store.events("fill"))]
    blocked: Counter[str] = Counter()
    skipped: Counter[str] = Counter()
    decided = 0
    for event in every:
        payload = event.payload
        if payload.get("decided"):
            decided += 1
        for reason in payload.get("blocked_by", ()):  # type: ignore[attr-defined]
            blocked[str(reason).split(":")[0]] += 1
        for reason, count in dict(payload.get("skipped", {})).items():  # type: ignore[call-overload]
            skipped[str(reason)] += int(count)
    opens = sorted(datetime.fromisoformat(str(e.payload["open_at"])) for e in applied)
    series_count = len({e.payload["key"] for e in every}) or 1
    expected = (
        int((opens[-1] - opens[0]) / config.step) + 1 if opens and len(opens) > 1 else len(opens)
    )
    points, curve_note = equity_curve(applied, config, key)
    if points:  # figures of one window: the curve's, so ratios and trades describe the same time
        fills = [f for f in fills if f.filled_at >= points[0].as_of]
    eq: tuple[Metric, ...] = ()
    tr: tuple[Metric, ...] = ()
    act: tuple[Metric, ...] = ()
    trades_closed = 0
    try:
        if len(points) >= 2:
            eq = equity_metrics(points, spec)
            act = activity_metrics(points, fills, spec)
        book = build_trades(fills)
        trades_closed = len(book.trades)
        tr = trade_metrics(book.trades, spec)
        open_positions = book.open_positions
    except (SeriesError, TradeError) as exc:
        curve_note = f"{curve_note or ''} metrics unavailable: {exc}".strip()
        open_positions = tuple(str(k) for k in status.get("positions", ()))  # type: ignore[attr-defined]
    outcomes = Counter(str(p["outcome"]) for p in risks)
    reasons = Counter(str(r) for p in risks for r in p["reason_codes"])  # type: ignore[attr-defined]
    returns = max(len(points) - 1, 0)
    assessment: Assessment
    if not fills:
        assessment, why = "no_activity", "no fill happened in the window"
    elif returns < spec.min_returns or trades_closed < spec.min_trades:
        assessment = "inconclusive"
        why = (
            f"{returns} returns (min {spec.min_returns}) and {trades_closed} closed trades "
            f"(min {spec.min_trades}) are too few to say anything"
        )
    else:
        assessment, why = "observed", "sample large enough to describe; this is not an approval"
    activity = Activity(
        signals=len(_payloads(store.events("signal"))),
        risk_outcomes=dict(sorted(outcomes.items())),
        risk_reasons=dict(sorted(reasons.items())),
        skipped=dict(sorted(skipped.items())),
        orders=len(store.events("order")),
        fills=len(fills),
        fees=sum((f.fee for f in fills), Decimal(0)),
        slippage=sum((f.slippage_cost for f in fills), Decimal(0)),
    )
    last = opens[-1] + config.step if opens else config.started_at
    return AccountReport(
        account_id=config.account_id,
        label=config.label,
        config_fingerprint=config.fingerprint(),
        assessment=assessment,
        assessment_reason=why,
        coverage=Coverage(
            first_bar=opens[0] if opens else None,
            last_bar=opens[-1] if opens else None,
            bars_applied=len(every),
            bars_expected=expected * series_count,
            decided_bars=decided,
            blocked_bars=len(every) - decided,
            blocked_reasons=dict(sorted(blocked.items())),
            series_gaps_accepted=int(str(status.get("unobserved_bars", 0))),
        ),
        activity=activity,
        equity_metrics=eq,
        trade_metrics=tr,
        activity_metrics=act,
        curve_points=len(points),
        curve_note=curve_note,
        open_positions=open_positions,
        alerts=tuple(evaluate_alerts(status, config, last)),
    )


def evaluate_alerts(status: Mapping[str, object], config: PaperConfig, at: datetime) -> list[Alert]:
    """Structured alerts from an engine status; local, never sent anywhere."""

    account = config.account_id
    found: list[Alert] = []

    def add(level: Level, code: str, message: str) -> None:
        found.append(Alert(level=level, code=code, message=message, account_id=account, at=at))

    if status.get("halted"):
        add("critical", "halted", f"account halted: {status['halted']}")
    if status.get("breaker") != "armed":
        add("critical", "breaker", f"breaker is {status.get('breaker')}")
    for series, reason in dict(status.get("blocked_series", {})).items():  # type: ignore[call-overload]
        add("critical", "series_blocked", f"{series}: {reason}")
    if int(str(status.get("unobserved_bars", 0))) > 0:
        add("warning", "unobserved_bars", "bars were declared lost: stops there were not observed")
    guard = dict(status.get("guard", {}))  # type: ignore[call-overload]
    for reason in guard.get("blocked_by", ()):
        add("warning", "decisions_blocked", f"new decisions blocked: {reason}")
    equity = Decimal(str(status["equity"]))
    peak = Decimal(str(status.get("peak_equity", status["equity"])))
    if peak > 0:
        drawdown = 1 - equity / peak
        if drawdown >= config.risk.max_drawdown:
            add("critical", "drawdown_limit", f"drawdown {drawdown:.2f} reached the policy limit")
        elif drawdown >= config.risk.max_drawdown * Decimal("0.8"):
            add("warning", "drawdown_near_limit", f"drawdown {drawdown:.2f} is near the limit")
    return found


def write_alerts(path: Path, alerts: Sequence[Alert]) -> int:
    """Append alerts as JSON lines; an alert identical to the last one of its kind is skipped."""

    path.parent.mkdir(parents=True, exist_ok=True)
    seen: dict[tuple[str, str], str] = {}
    if path.exists():
        for line in path.read_text(encoding="utf-8").splitlines():
            try:
                item = json.loads(line)
                seen[(item["account_id"], item["code"])] = item["message"]
            except ValueError, KeyError:
                continue  # a damaged line never stops the alerts
    written = 0
    with path.open("a", encoding="utf-8") as handle:
        for alert in alerts:
            if seen.get((alert.account_id, alert.code)) == alert.message:
                continue
            handle.write(alert.model_dump_json() + "\n")
            seen[(alert.account_id, alert.code)] = alert.message
            written += 1
    return written


class Divergence(BaseModel):
    """Paper against an ideal replay of the same candles (a fresh account, no outages)."""

    model_config = _Frozen

    orders_paper: int
    orders_replay: int
    only_in_paper: tuple[str, ...]
    only_in_replay: tuple[str, ...]
    fills_paper: int
    fills_replay: int
    fills_only_in_paper: int
    fills_only_in_replay: int
    price_differences: int
    max_price_difference: Annotated[ExactDecimal, Field(ge=0)]
    paper_blocked_bars: int
    replay_blocked_bars: int
    explanation: str


def divergence(paper: PaperStore, replay: PaperStore) -> Divergence:
    """Compare what two journals of the same candles ordered and filled."""

    p_orders = {e.event_id for e in paper.events("order")}
    r_orders = {e.event_id for e in replay.events("order")}
    p_fills = {e.event_id: e.payload for e in paper.events("fill")}
    r_fills = {e.event_id: e.payload for e in replay.events("fill")}
    shared = p_fills.keys() & r_fills.keys()
    worst = Decimal(0)
    different = 0
    for fill_id in shared:
        gap = abs(Decimal(str(p_fills[fill_id]["price"])) - Decimal(str(r_fills[fill_id]["price"])))
        if gap:
            different += 1
            worst = max(worst, gap)

    def blocked(store: PaperStore) -> int:
        return sum(1 for e in store.events("bar_applied") if e.payload.get("blocked_by"))

    p_blocked, r_blocked = blocked(paper), blocked(replay)
    only_p = tuple(sorted(p_orders - r_orders))
    only_r = tuple(sorted(r_orders - p_orders))
    if not (only_p or only_r or different or p_fills.keys() ^ r_fills.keys()):
        text = "paper and replay ordered and filled the same"
    else:
        text = (
            f"paper differed from the replay: {len(only_r)} orders only in replay, "
            f"{len(only_p)} only in paper, {different} fills at another price; "
            f"{p_blocked} paper bars were blocked from deciding"
            + ("" if p_blocked else " (no blocked bar explains it: cause undetermined)")
        )
    return Divergence(
        orders_paper=len(p_orders),
        orders_replay=len(r_orders),
        only_in_paper=only_p,
        only_in_replay=only_r,
        fills_paper=len(p_fills),
        fills_replay=len(r_fills),
        fills_only_in_paper=len(p_fills.keys() - r_fills.keys()),
        fills_only_in_replay=len(r_fills.keys() - p_fills.keys()),
        price_differences=different,
        max_price_difference=worst,
        paper_blocked_bars=p_blocked,
        replay_blocked_bars=r_blocked,
        explanation=text,
    )
