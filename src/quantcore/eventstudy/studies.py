"""Initial studies (05.4): protocol builders, event adapters and the F8 extension contract.

The builders write the *protocol only*: hypothesis, null, outcome, universe, windows,
controls, test family and thresholds. Thresholds are development choices declared here
and frozen by ``freeze`` before the holdout is read; nothing is tuned afterwards.

Declared reductions (each is a limit, not a hidden choice):

* EH-03 measures volatility (variance ratio) after a funding or open-interest extreme.
  Squeeze incidence needs liquidation history that exists only during live collection
  and depth needs book history; both stay ``not_assessable`` until collected.
* EH-05 uses candle-structure candidates only (stop hunt, fair value gap); the book and
  trade sequences of the full hypothesis need a long simultaneous collection.
* SES-01 is the scheduled NYSE open, from the official calendar versions.
"""

from collections.abc import Callable, Iterable, Mapping, Sequence
from dataclasses import dataclass
from datetime import UTC, datetime, time, timedelta
from decimal import Decimal
from zoneinfo import ZoneInfo

from quantcore.intelligence.anomaly_controls import deduplicate
from quantcore.intelligence.evidence import UNKNOWN, MarketEvidence
from quantcore.intelligence.market_calendar import ScheduledEvent

from .contracts import FamilySpec, HypothesisProtocol, StudyEvent

DEFAULT_COOLDOWN = timedelta(hours=1)
VARIANCE_DEFINITION = (
    "(variance rate in [t0, t0+H)) / (rate in the estimation window) - 1, "
    "minus the mean of the matched controls"
)
ORIENTED_DEFINITION = "orientation * (return of [t0, t0+H) minus the matched controls' mean)"


@dataclass(frozen=True)
class Windows:
    """Declared time axis of a study: the cut between development and holdout."""

    development_end: datetime
    embargo: timedelta
    holdout_start: datetime
    holdout_end: datetime


def _offsets(step: timedelta, days: int = 12) -> tuple[timedelta, ...]:
    """Placebo shifts of whole days (the same time of day) in both directions."""

    day = timedelta(days=1)
    shifts = [day * k for k in range(2, days + 1)]
    return tuple(sorted({s for s in (*shifts, *(-s for s in shifts)) if s % step == timedelta(0)}))


def _base(
    *,
    hypothesis_id: str,
    protocol_id: str,
    family: FamilySpec,
    hypothesis: str,
    null: str,
    universe: Sequence[str],
    windows: Windows,
    step: timedelta,
    horizon: timedelta,
    **fields: object,
) -> HypothesisProtocol:
    common: dict[str, object] = {
        "estimation_length": timedelta(hours=6),
        "estimation_gap": timedelta(0),
        "control_stride": 3,
        "outcome_delay": timedelta(seconds=10),
        "min_effect": Decimal("0.1"),
        "alpha": Decimal("0.05"),
        "confidence": Decimal("0.95"),
        "resamples": 2000,
        "seed": 5,
        "placebo_offsets": _offsets(step),
        "min_placebos": 20,
        "sensitivity_horizons": (horizon * 2,),
    }
    common.update(fields)
    return HypothesisProtocol(
        hypothesis_id=hypothesis_id,
        protocol_id=protocol_id,
        family=family,
        hypothesis=hypothesis,
        null_hypothesis=null,
        universe=tuple(sorted(universe)),
        development_end=windows.development_end,
        embargo=windows.embargo,
        holdout_start=windows.holdout_start,
        holdout_end=windows.holdout_end,
        step=step,
        horizon=horizon,
        **common,
    )


def eh03_protocols(
    universe: Sequence[str], windows: Windows, step: timedelta = timedelta(minutes=5)
) -> tuple[HypothesisProtocol, HypothesisProtocol]:
    """EH-03 (funding and open-interest extremes) as a two-test family."""

    ids = ("EH-03.funding-extreme", "EH-03.open-interest-extreme")
    family = FamilySpec(family_id="EH-03", members=tuple(sorted(ids)))
    inclusion = (
        "relative-extreme evidence in state extreme_high or extreme_low, valid quality",
        "event known (known_at) before the outcome window opens",
    )
    exclusion = (
        "events whose estimation window overlaps an earlier event of the series",
        "events without matched controls or a complete estimation window",
    )
    return (
        _base(
            hypothesis_id="EH-03",
            protocol_id=ids[0],
            family=family,
            hypothesis="After a funding-rate extreme the realized variance rises against its "
            "estimation window, net of matched non-event windows.",
            null="The abnormal variance change after funding extremes has mean zero.",
            universe=universe,
            windows=windows,
            step=step,
            horizon=timedelta(hours=2),
            direction="positive",
            outcome_kind="variance_ratio",
            outcome_definition=VARIANCE_DEFINITION,
            exposure="funding_extreme",
            inclusion=inclusion,
            exclusion=exclusion,
        ),
        _base(
            hypothesis_id="EH-03",
            protocol_id=ids[1],
            family=family,
            hypothesis="After an open-interest extreme the realized variance rises against its "
            "estimation window, net of matched non-event windows.",
            null="The abnormal variance change after open-interest extremes has mean zero.",
            universe=universe,
            windows=windows,
            step=step,
            horizon=timedelta(hours=2),
            direction="positive",
            outcome_kind="variance_ratio",
            outcome_definition=VARIANCE_DEFINITION,
            exposure="open_interest_extreme",
            inclusion=inclusion,
            exclusion=exclusion,
        ),
    )


def eh05_protocols(
    universe: Sequence[str], windows: Windows, step: timedelta = timedelta(minutes=5)
) -> tuple[HypothesisProtocol, HypothesisProtocol]:
    """EH-05 (candle structure candidates) as a two-test family; orientation is the
    direction of the hypothesized move: reversal for a stop hunt, continuation for a gap."""

    ids = ("EH-05.fair-value-gap-continuation", "EH-05.stop-hunt-reversal")
    family = FamilySpec(family_id="EH-05", members=ids)
    exclusion = (
        "events whose estimation window overlaps an earlier event of the series",
        "events without matched controls or a complete estimation window",
    )
    return (
        _base(
            hypothesis_id="EH-05",
            protocol_id=ids[0],
            family=family,
            hypothesis="After an open fair value gap the price keeps moving in the direction "
            "of the gap, beyond matched non-event windows.",
            null="The oriented abnormal return after fair value gaps has mean zero.",
            universe=universe,
            windows=windows,
            step=step,
            horizon=timedelta(hours=1),
            direction="positive",
            oriented=True,
            outcome_kind="forward_return",
            outcome_definition=ORIENTED_DEFINITION,
            exposure="fair_value_gap",
            inclusion=("bullish or bearish fair value gap open, valid quality",),
            exclusion=exclusion,
            min_effect=Decimal("0.0005"),
        ),
        _base(
            hypothesis_id="EH-05",
            protocol_id=ids[1],
            family=family,
            hypothesis="After a stop-hunt candidate the price reverses against the probe, "
            "beyond matched non-event windows.",
            null="The oriented abnormal return after stop-hunt candidates has mean zero.",
            universe=universe,
            windows=windows,
            step=step,
            horizon=timedelta(hours=1),
            direction="positive",
            oriented=True,
            outcome_kind="forward_return",
            outcome_definition=ORIENTED_DEFINITION,
            exposure="stop_hunt_candidate",
            inclusion=("stop_hunt_up_candidate or stop_hunt_down_candidate, valid quality",),
            exclusion=exclusion,
            min_effect=Decimal("0.0005"),
        ),
    )


def session_protocols(
    universe: Sequence[str], windows: Windows, step: timedelta = timedelta(minutes=5)
) -> tuple[HypothesisProtocol]:
    """SES-01: activity after the scheduled NYSE regular open (session-matched controls)."""

    pid = "SES-01.nyse-open-activity"
    return (
        _base(
            hypothesis_id="SES-01",
            protocol_id=pid,
            family=FamilySpec(family_id="SES-01", members=(pid,)),
            hypothesis="Realized variance in the first hour after the scheduled NYSE regular "
            "open exceeds the same hour of matched non-open windows.",
            null="The abnormal variance change after the NYSE open has mean zero.",
            universe=universe,
            windows=windows,
            step=step,
            horizon=timedelta(hours=1),
            direction="positive",
            outcome_kind="variance_ratio",
            outcome_definition=VARIANCE_DEFINITION,
            exposure="nyse_open",
            inclusion=("official regular-session open known by the calendar version",),
            exclusion=("events whose estimation window overlaps an earlier event",),
            controls=("session", "daytype", "volatility", "volume"),
            # daily weekday events leave no weekday controls inside the session block:
            # the contrast is unidentifiable on this cadence and reports no_matched_controls
        ),
    )


# --- event adapters -------------------------------------------------------------------


def events_from_evidence(
    evidence: Iterable[MarketEvidence],
    *,
    method: str,
    states: Mapping[str, int],
    exposure: str,
    key_of: Callable[[MarketEvidence], str],
    cooldown: timedelta = DEFAULT_COOLDOWN,
) -> tuple[StudyEvent, ...]:
    """Events from valid evidence of ``method`` in ``states`` (state -> orientation).

    Repeated detections of one episode within ``cooldown`` keep the first. The outcome
    window opens at ``knowledge_time`` or later, never at the cutoff of an evidence that
    was published afterwards.
    """

    ordered = sorted(
        (e for e in evidence if e.method == method and e.state != UNKNOWN and e.state in states),
        key=lambda e: (e.as_of, e.state),
    )
    kept, _ = deduplicate(ordered, cooldown=cooldown, quiet=frozenset())
    return tuple(
        StudyEvent(
            event_id=f"{item.method}|{item.instrument}|{item.state}|{item.as_of.isoformat()}",
            key=key_of(item),
            event_time=item.as_of,
            known_at=item.knowledge_time,
            exposure=exposure,
            reference=item.fingerprint(),
            orientation=1 if states[item.state] >= 0 else -1,
        )
        for item in kept
    )


def events_from_calendar(
    scheduled: Iterable[ScheduledEvent],
    *,
    key: str,
    exchange: str,
    kind: str,
    phase: str,
    exposure: str,
    retrospective: bool = False,
) -> tuple[StudyEvent, ...]:
    """Scheduled events of one exchange kind and phase; the latest calendar version wins.

    ``known_at`` is the calendar version's. With ``retrospective`` (a calendar copy read
    after the events happened) the schedule is *assumed* public at its time, so
    ``known_at`` is the event time; that hindsight is marked in the reference and the
    study must then be declared retrospective, which caps it as exploratory.
    """

    newest: dict[str, ScheduledEvent] = {}
    for item in scheduled:
        if item.exchange == exchange and item.kind == kind and item.phase == phase:
            current = newest.get(item.event_id)
            if current is None or item.known_at > current.known_at:
                newest[item.event_id] = item
    return tuple(
        StudyEvent(
            event_id=f"{key}|{e.event_id}",
            key=key,
            event_time=e.scheduled_at,
            known_at=min(e.known_at, e.scheduled_at) if retrospective else e.known_at,
            exposure=exposure,
            reference=f"{e.calendar}:{e.event_id}" + (":retrospective" if retrospective else ""),
        )
        for e in sorted(newest.values(), key=lambda e: (e.scheduled_at, e.event_id))
    )


def eh04_protocols(
    universe: Sequence[str], windows: Windows, step: timedelta = timedelta(minutes=5)
) -> tuple[HypothesisProtocol]:
    """EH-04 (macro releases): realized variance after the scheduled release of payroll or CPI.

    The hypothesis does not need a consensus or a surprise: it asks only whether the hour after
    a major release is more volatile than matched hours without one. A directional or surprise
    version needs a consensus known before the event and stays ``blocked`` (see ``EXTENSIONS``).
    """

    pid = "EH-04.macro-release-volatility"
    return (
        _base(
            hypothesis_id="EH-04",
            protocol_id=pid,
            family=FamilySpec(family_id="EH-04", members=(pid,)),
            hypothesis="Realized variance in the first hour after a scheduled payroll or CPI "
            "release exceeds the same hour of matched windows without a release.",
            null="The abnormal variance change after macro releases has mean zero.",
            universe=universe,
            windows=windows,
            step=step,
            horizon=timedelta(hours=1),
            direction="positive",
            outcome_kind="variance_ratio",
            outcome_definition=VARIANCE_DEFINITION,
            exposure="macro_release",
            inclusion=("first release of payroll or CPI at its assumed official release time",),
            exclusion=("events whose estimation window overlaps an earlier event",),
            controls=("session", "daytype", "volatility", "volume"),
        ),
    )


def events_from_macro(
    events: Iterable[object],
    *,
    keys: Sequence[str],
    exposure: str,
    release_time: time,
    zone: str,
    retrospective: bool = True,
) -> tuple[StudyEvent, ...]:
    """Study events from initial macro releases, one per series key.

    The sources give release *dates*; the official release time (an assumption declared by
    the caller, e.g. 08:30 America/New_York for BLS) places the event inside that day. The
    release is public at that moment, so ``known_at`` equals the event time; that premise is
    marked in the reference, and with ``retrospective`` (the history was read after the
    fact) the study is capped as exploratory.
    """

    out: list[StudyEvent] = []
    tz = ZoneInfo(zone)
    for item in events:
        series = getattr(item, "series_id", "macro")
        vintage_day = getattr(item, "vintage", None)
        if vintage_day is None:
            continue
        at = datetime.combine(vintage_day, release_time, tz).astimezone(UTC)
        for key in keys:
            out.append(
                StudyEvent(
                    event_id=f"{key}|macro|{series}|{vintage_day.isoformat()}",
                    key=key,
                    event_time=at,
                    known_at=at,
                    exposure=exposure,
                    reference=f"macro:{series}:{vintage_day.isoformat()}:assumed_time_{release_time}"
                    + (":retrospective" if retrospective else ""),
                )
            )
    return tuple(sorted(out, key=lambda e: (e.event_time, e.key)))


# --- F8 extension contract ------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class ExtensionSpec:
    """What a hypothesis needs from F8 before the same engine can test it."""

    hypothesis_id: str
    needs: tuple[str, ...]
    status: str = "blocked_until_f8"
    reason: str = ""


EXTENSIONS: tuple[ExtensionSpec, ...] = (
    ExtensionSpec(
        "EH-01",
        (
            "mempool and block-interval events with first-observation time",
            "depth or spread history",
        ),
        "not_assessable",
        "blocks and mempool are observed only from the 08.2 start; no first-observation history "
        "and no depth history exist, so any past window would be reconstructed hindsight",
    ),
    ExtensionSpec(
        "EH-02",
        ("halving block height and effective availability", "long BTC history"),
        "not_assessable_sample",
        "four halvings exist; the Binance Spot history starts in 2017, so at most two (2020, "
        "2024) have candles: descriptive only, no inference",
    ),
    ExtensionSpec(
        "EH-04",
        ("first-release macro values with vintages", "consensus available before the event"),
        "protocol_ready_exploratory",
        "eh04_protocols tests volatility after releases without a consensus; the directional "
        "or surprise version stays blocked: no consensus source known before the event",
    ),
    ExtensionSpec(
        "EH-06",
        ("confirmed news events grouped by original event", "first verifiable availability"),
        "not_assessable",
        "news is observed only prospectively from 08.3 and the aggregator was rate limited: "
        "no history of first availability to test against",
    ),
)
"""Any of these becomes a study by emitting ``StudyEvent`` rows with ``known_at`` that
honours the first availability, plus candle series: the engine and verdict are shared."""
