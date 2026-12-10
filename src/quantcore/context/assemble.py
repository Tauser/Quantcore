"""Build the contextual assessment from the local stores (shared by the API and smokes)."""

from datetime import UTC, datetime, timedelta
from pathlib import Path

from quantcore.context.adapters import (
    chain_evidence,
    macro_evidence,
    news_evidence,
    upcoming_events,
)
from quantcore.context.fusion import (
    DEFAULT_WEIGHTS,
    ContextAssessment,
    Evidence,
    Upcoming,
    assess,
    freeze_weights,
)
from quantcore.macro.store import MacroStore
from quantcore.news.catalog import SOURCES
from quantcore.news.classify import classify, verify
from quantcore.news.dedup import cluster
from quantcore.news.events import news_events
from quantcore.news.store import NewsStore
from quantcore.onchain.chain import ChainStore

WEIGHTS_FROZEN_AT = datetime(2026, 12, 9, tzinfo=UTC)
HORIZON = timedelta(days=3)


def assemble(
    asset: str,
    as_of: datetime,
    *,
    macro: Path | None = None,
    onchain: Path | None = None,
    news: Path | None = None,
) -> tuple[ContextAssessment, tuple[str, ...]]:
    """The assessment at ``as_of`` and the names of what was missing or set aside."""

    evidence: list[Evidence] = []
    upcoming: list[Upcoming] = []
    absent: list[str] = ["market-fusion (not computed here)"]
    if macro is not None and macro.is_file():
        store = MacroStore(macro, read_only=True)
        found, missing = macro_evidence(store, as_of)
        evidence += found
        absent += [f"macro:{m}" for m in missing]
        upcoming += upcoming_events(store, {50: "employment", 10: "cpi"}, as_of, HORIZON)
        store.close()
    else:
        absent.append("macro store")
    if onchain is not None and onchain.is_file():
        chain = ChainStore(onchain, read_only=True)
        tip = chain.tip(as_of)
        if tip is not None:
            evidence += chain_evidence(tip[0], as_of)
        chain.close()
    else:
        absent.append("onchain store")
    if news is not None and news.is_file():
        feed = NewsStore(news, read_only=True)
        specs = {s.source_id: s for s in SOURCES}
        groups = cluster(feed.as_of(as_of))
        info = {
            g.original.item_id: verify(classify(g.original, specs[g.original.source_id]), g, specs)
            for g in groups
            if g.original.source_id in specs
        }
        found_news, aside = news_evidence(news_events(groups, info))
        evidence += found_news
        absent += [f"news:{item.split(':')[0]}" for item in aside[:3]]
        feed.close()
    else:
        absent.append("news store")
    weights = freeze_weights(DEFAULT_WEIGHTS, WEIGHTS_FROZEN_AT)
    result = assess(asset, as_of, HORIZON, evidence, upcoming, weights)
    return result, tuple(sorted(set(absent)))
