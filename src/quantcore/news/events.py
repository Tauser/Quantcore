"""News items as events for the future study EH-06; no causal claim (F8.3).

``instant`` is ``available_at`` (when this system could use the item), never the claimed
publication time. Republications and disputed clusters are carried, not hidden, so a study
can exclude them. Nothing here says that an item moved a price.
"""

from collections.abc import Mapping, Sequence

from pydantic import BaseModel, ConfigDict

from quantcore.domain.ohlcv import UTCTimestamp
from quantcore.news.contracts import Classified
from quantcore.news.dedup import Cluster

_Frozen = ConfigDict(frozen=True, extra="forbid", strict=True)


class NewsEvent(BaseModel):
    model_config = _Frozen

    event_id: str
    instant: UTCTimestamp
    published_at: UTCTimestamp | None
    kind: str
    event_types: tuple[str, ...]
    assets: tuple[str, ...]
    confidence: str
    independent_sources: int
    disputed: bool
    republications: int
    note: str = "an item is not a cause; use only for descriptive or controlled studies"


def news_events(
    clusters: Sequence[Cluster], classified: Mapping[str, Classified]
) -> list[NewsEvent]:
    """One event per cluster, at the original's availability."""

    out: list[NewsEvent] = []
    for group in clusters:
        info = classified.get(group.original.item_id)
        if info is None or info.relevance == "none":
            continue
        out.append(
            NewsEvent(
                event_id=f"news:{group.original.item_id}",
                instant=group.original.available_at,
                published_at=group.original.published_at,
                kind=info.kind,
                event_types=info.event_types,
                assets=info.assets,
                confidence=info.confidence,
                independent_sources=group.independent_sources,
                disputed=group.disputed,
                republications=len(group.republications),
            )
        )
    return sorted(out, key=lambda e: (e.instant, e.event_id))
