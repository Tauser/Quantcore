"""Evidence of each family from the layers of F8 and the Market Fusion of F3.6.

The directions here are **declared development conventions**, not findings: a rising policy
rate is read as tightening (unfavorable for risk assets), a rising broad dollar index as
unfavorable, rising equity indexes and central-bank balance sheet as favorable. Series whose
sign is genuinely ambiguous (payroll, unemployment, oil) are neutral on purpose. Chain
metrics carry no validated direction and are neutral context. News counts only when the
source is the party itself or independent sources agree; an unconfirmed claim is set aside
and named. None of this is validated; ``fusion-context/v1`` says so in every output.
"""

from collections.abc import Mapping, Sequence
from datetime import datetime, timedelta
from decimal import Decimal

from quantcore.context.fusion import Direction, Evidence, Upcoming
from quantcore.intelligence.fusion import AssetAssessment
from quantcore.macro.catalog import BY_ID
from quantcore.macro.pit import as_of as pit_as_of
from quantcore.macro.pit import release_events
from quantcore.macro.store import MacroStore
from quantcore.news.events import NewsEvent
from quantcore.onchain.metrics import halving_info

# +1: a rise is read as favorable; -1: a rise is read as unfavorable; 0: ambiguous, neutral.
MACRO_SIGN: Mapping[str, int] = {
    "policy-rate-effective": -1,
    "treasury-10y": -1,
    "treasury-2y": -1,
    "cpi-all-items": -1,
    "usd-broad-index": -1,
    "vix-close": -1,
    "sp500-close": 1,
    "nasdaq-composite-close": 1,
    "fed-balance-sheet": 1,
    "us-m2": 1,
    "payroll-total-nonfarm": 0,
    "unemployment-rate": 0,
    "wti-crude": 0,
}
LOOKBACK = timedelta(days=500)  # two latest periods of a quarterly series fit
FAILURE_TYPES = frozenset({"insolvency", "exchange_failure", "protocol_failure"})
MACRO_RULE = (
    "sign of the latest known change of the level times a declared convention (unvalidated); "
    "index levels such as CPI and M2 rise almost always, so their reading is biased by design"
)


def _direction(change: Decimal, sign: int) -> Direction:
    if change == 0 or sign == 0:
        return "neutral"
    return "favorable" if change * sign > 0 else "unfavorable"


def macro_evidence(store: MacroStore, as_of: datetime) -> tuple[list[Evidence], list[str]]:
    """One reading per dataset from the values known at ``as_of``; returns evidence and misses.

    The population is the dataset's topic, so a primary series and its proxy, or two
    maturities of the yield curve, cast one vote together.
    """

    out: list[Evidence] = []
    missing: list[str] = []
    for dataset_id, sign in MACRO_SIGN.items():
        spec = BY_ID[dataset_id]
        recent = store.vintages(spec.series_id, as_of.date() - LOOKBACK)
        known = [r for r in pit_as_of(recent, as_of) if r.value is not None]
        if len(known) < 2:
            missing.append(dataset_id)
            continue
        last, previous = known[-1], known[-2]
        assert last.value is not None and previous.value is not None
        change = last.value - previous.value
        out.append(
            Evidence(
                family="macro",
                name=dataset_id,
                population=spec.topic,
                direction=_direction(change, sign),
                reference=f"{spec.series_id}:{last.period.isoformat()}:vintage-{last.vintage.isoformat()}",
                known_at=last.known_at,
                rule=MACRO_RULE,
            )
        )
    return out, missing


def chain_evidence(tip_height: int, observed_at: datetime) -> list[Evidence]:
    """Neutral chain context: where the chain is in its halving epoch (no direction claimed)."""

    info = halving_info(tip_height)
    return [
        Evidence(
            family="chain",
            name="halving-epoch",
            population="bitcoin-chain",
            direction="neutral",
            reference=f"height:{tip_height};epoch:{info.epoch};blocks_to_halving:{info.blocks_remaining}",
            known_at=observed_at,
            rule="no validated direction for chain metrics; context only",
        )
    ]


def news_evidence(events: Sequence[NewsEvent]) -> tuple[list[Evidence], list[str]]:
    """Events whose source is the party or independently confirmed; claims are set aside."""

    out: list[Evidence] = []
    set_aside: list[str] = []
    for event in events:
        if event.kind in ("unconfirmed_claim", "interpretation") or event.disputed:
            set_aside.append(
                f"{event.kind}{':disputed' if event.disputed else ''}:{event.event_id}"
            )
            continue
        failure = bool(FAILURE_TYPES & set(event.event_types))
        out.append(
            Evidence(
                family="news",
                name=event.event_id,
                population=event.event_id,  # one cluster, one vote: republications already merged
                direction="unfavorable" if failure else "neutral",
                reference=f"{event.event_id}:{','.join(event.event_types) or 'unclassified'}",
                known_at=event.instant,
                rule="failure and insolvency read as unfavorable; others neutral (unvalidated)",
            )
        )
    return out, set_aside


def market_evidence(assessment: AssetAssessment | None, known_at: datetime) -> list[Evidence]:
    """The Market Fusion (F3.6) as one family; an abstained or missing one contributes nothing."""

    if assessment is None or assessment.status == "abstained" or assessment.direction_index is None:
        return []
    index = assessment.direction_index
    direction: Direction = "favorable" if index > 0 else "unfavorable" if index < 0 else "neutral"
    return [
        Evidence(
            family="market",
            name="market-fusion-v1",
            population=f"market-fusion:{assessment.asset}",
            direction=direction,
            reference=f"fusion:{assessment.asset}:{assessment.as_of.isoformat()}",
            known_at=known_at,
            rule="sign of the direction index of the Market Fusion v1",
        )
    ]


def upcoming_events(
    store: MacroStore,
    release_ids: Mapping[int, str],
    as_of: datetime,
    horizon: timedelta,
    tip_height: int | None = None,
) -> list[Upcoming]:
    """Scheduled releases already listed at ``as_of``, plus a halving if the estimate is near.

    A release counts only if its date was listed before ``as_of`` (a date learned later is not
    known then). The halving time is an *estimate* from the target spacing and is named so.
    """

    out = []
    for release_id, name in release_ids.items():
        for e in release_events(store, release_id, as_of):
            if e.state != "scheduled":
                continue
            start = e.usable_from - timedelta(days=1)  # 00:00 UTC of the release date
            out.append(
                Upcoming(
                    name=f"release:{name}",
                    at=start,
                    until=start + timedelta(days=1),
                    kind="release",
                    known_at=e.listed_at,
                )
            )
    if tip_height is not None:
        info = halving_info(tip_height)
        if info.estimated_seconds_remaining is not None:
            eta = as_of + timedelta(seconds=info.estimated_seconds_remaining)
            out.append(Upcoming(name="halving(estimated)", at=eta, kind="chain", known_at=as_of))
    return out
