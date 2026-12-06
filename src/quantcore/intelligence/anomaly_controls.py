"""Controls shared by the F3.4 anomaly detectors: repetition, session, regime, errors.

* ``deduplicate`` keeps one event per run of the same method, instrument and state:
  overlapping windows re-detect one episode at consecutive cutoffs, and counting each
  cutoff would inflate event rates (and double count in a later fusion).
* ``session_of`` assigns fixed UTC hour blocks, declared here, so rates can be
  compared within the same time of day.
* ``event_rates`` stratifies detections by any key (session, regime label).
* ``detection_report`` scores detectors on labeled synthetic cases. Abstentions are
  reported apart: they are neither hits nor misses. Real samples have no ground
  truth of intent, so this report only applies to synthetic labels.
"""

from collections import Counter
from collections.abc import Callable, Iterable, Sequence
from dataclasses import dataclass
from datetime import datetime, timedelta
from decimal import Decimal
from typing import Literal

from quantcore.intelligence.evidence import UNKNOWN, MarketEvidence

type Session = Literal["asia", "europe", "us", "late"]
#: Fixed UTC blocks: [0, 8) asia, [8, 13) europe, [13, 21) us, [21, 24) late.
SESSIONS: tuple[tuple[int, Session], ...] = ((8, "asia"), (13, "europe"), (21, "us"), (24, "late"))


def session_of(moment: datetime) -> Session:
    hour = moment.hour
    for end, name in SESSIONS:
        if hour < end:
            return name
    raise AssertionError("hour outside the day")


def deduplicate(
    events: Iterable[MarketEvidence], *, cooldown: timedelta, quiet: frozenset[str]
) -> tuple[tuple[MarketEvidence, ...], int]:
    """Drop repeats of a state seen within ``cooldown`` of the previous detection.

    ``quiet`` names the non-event states (such as ``none``); they and abstentions
    reset nothing and are dropped. Events must be ordered by ``as_of``.
    """

    if cooldown <= timedelta(0):
        raise ValueError("cooldown must be positive")
    last: dict[tuple[str, str, str, str], datetime] = {}
    kept: list[MarketEvidence] = []
    suppressed = 0
    previous: datetime | None = None
    for item in events:
        if previous is not None and item.as_of < previous:
            raise ValueError("events must be ordered by cutoff")
        previous = item.as_of
        if item.state == UNKNOWN or item.state in quiet:
            continue
        # Instrument names carry no venue: the inputs do (BTC/USDT on two venues).
        venues = "+".join(sorted({source.series.venue for source in item.inputs}))
        key = (item.method, venues, item.instrument, item.state)
        seen = last.get(key)
        last[key] = item.as_of
        if seen is not None and item.as_of - seen <= cooldown:
            suppressed += 1
            continue
        kept.append(item)
    return tuple(kept), suppressed


def event_rates(
    evaluated: Sequence[MarketEvidence],
    events: Sequence[MarketEvidence],
    key: Callable[[MarketEvidence], str],
) -> dict[str, tuple[int, int]]:
    """Per stratum: (deduplicated events, valid evaluations)."""

    valid = Counter(key(item) for item in evaluated if item.quality == "valid")
    hits = Counter(key(item) for item in events)
    return {name: (hits.get(name, 0), count) for name, count in sorted(valid.items())}


@dataclass(frozen=True, slots=True)
class DetectionReport:
    true_positive: int
    false_positive: int
    true_negative: int
    false_negative: int
    abstained: int

    @property
    def precision(self) -> Decimal | None:
        flagged = self.true_positive + self.false_positive
        return Decimal(self.true_positive) / flagged if flagged else None

    @property
    def recall(self) -> Decimal | None:
        positive = self.true_positive + self.false_negative
        return Decimal(self.true_positive) / positive if positive else None

    @property
    def false_positive_rate(self) -> Decimal | None:
        negative = self.false_positive + self.true_negative
        return Decimal(self.false_positive) / negative if negative else None


def detection_report(
    cases: Iterable[tuple[MarketEvidence, bool]], *, positive: frozenset[str]
) -> DetectionReport:
    """Score evidence against synthetic labels (True = the pattern was planted)."""

    tp = fp = tn = fn = abstained = 0
    for evidence, planted in cases:
        if evidence.quality != "valid":
            abstained += 1
            continue
        flagged = evidence.state in positive
        if flagged and planted:
            tp += 1
        elif flagged:
            fp += 1
        elif planted:
            fn += 1
        else:
            tn += 1
    return DetectionReport(tp, fp, tn, fn, abstained)
