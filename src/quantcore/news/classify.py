"""Rule-based classification and relevance, versioned (F8.3).

A keyword taxonomy (English and Portuguese) assigns event types, assets and entities from a
declared watchlist. Relevance is ordinal (none, low, medium, high), never a probability.
Confidence comes from the *kind of source*, not from the wording. An item is a
``primary_statement`` when its source is the primary party, ``verified_news`` only when
independent sources agree on it (see ``verify``), an ``interpretation`` when the source is
an opinion outlet, and otherwise an ``unconfirmed_claim``.
"""

import re
from collections.abc import Mapping, Sequence
from typing import Literal

from quantcore.news.contracts import Classified, Confidence, EvidenceKind, Item, SourceSpec
from quantcore.news.dedup import Cluster

TAXONOMY_VERSION = "1"
EVENT_TYPES: Mapping[str, tuple[str, ...]] = {
    "regulation": (
        "regulation",
        "regulator",
        "sec ",
        "cftc",
        "lawsuit",
        "ban",
        "license",
        "regulação",
        "regulamenta",
    ),
    "geopolitics": (
        "sanction",
        "war",
        "tariff",
        "ceasefire",
        "embargo",
        "geopolit",
        "sanção",
        "guerra",
    ),
    "macro": (
        "inflation",
        "interest rate",
        "rate decision",
        "fomc",
        "payroll",
        "gdp",
        "cpi",
        "juros",
        "inflação",
    ),
    "insolvency": (
        "bankrupt",
        "insolven",
        "chapter 11",
        "default",
        "falência",
        "recuperação judicial",
    ),
    "exchange_failure": (
        "exchange halt",
        "withdrawals suspended",
        "exchange hack",
        "outage",
        "suspende saques",
    ),
    "protocol_failure": ("exploit", "hack", "vulnerability", "depeg", "bridge attack", "rug pull"),
    "institutional": (
        "etf",
        "custody",
        "treasury purchase",
        "filing",
        "approval",
        "adoption",
        "institutional",
    ),
    "token_unlock": ("token unlock", "unlock schedule", "vesting", "cliff unlock"),
}
ASSETS: Mapping[str, tuple[str, ...]] = {
    "BTC": ("bitcoin", "btc"),
    "ETH": ("ethereum", "ether ", "eth "),
    "USDT": ("tether", "usdt"),
    "USDC": ("usdc", "circle"),
    "SOL": ("solana",),
}
ENTITIES: tuple[str, ...] = (
    "SEC",
    "CFTC",
    "Federal Reserve",
    "ECB",
    "Binance",
    "Coinbase",
    "BlackRock",
    "Tether",
    "Circle",
    "Treasury",
)
_LEVELS = ("none", "low", "medium", "high")


def _find(text: str, table: Mapping[str, tuple[str, ...]]) -> tuple[str, ...]:
    low = f" {text.lower()} "
    return tuple(
        name for name, words in table.items() if any(_present(w.strip(), low) for w in words)
    )


def _present(word: str, low: str) -> bool:
    """A keyword at a word start; short ones also at a word end ("war" is not "award")."""

    tail = r"\b" if len(word) <= 4 else ""
    return re.search(r"\b" + re.escape(word) + tail, low) is not None


def classify(item: Item, source: SourceSpec) -> Classified:
    text = f"{item.title} {item.excerpt}"
    types = _find(text, EVENT_TYPES)
    assets = _find(text, ASSETS)
    entities = tuple(e for e in ENTITIES if re.search(rf"\b{re.escape(e)}\b", text))
    hits = len(types) + (1 if assets else 0) + (1 if entities else 0)
    relevance: Literal["none", "low", "medium", "high"] = (
        _LEVELS[min(3, hits)] if types else ("low" if assets else "none")  # type: ignore[assignment]
    )
    confidence: Confidence = "high" if source.trust == "primary" else "low"
    kind: EvidenceKind = (
        "interpretation"
        if source.opinion
        else "primary_statement"
        if source.trust == "primary"
        else "unconfirmed_claim"
    )
    return Classified(
        item_id=item.item_id,
        taxonomy_version=TAXONOMY_VERSION,
        event_types=types,
        assets=assets,
        entities=entities,
        relevance=relevance,
        confidence=confidence,
        kind=kind,
    )


def verify(classified: Classified, group: Cluster, sources: Mapping[str, SourceSpec]) -> Classified:
    """Promote a secondary claim to ``verified_news`` only if an independent source agrees.

    Independence means a different source *and* a different domain; republications of one
    wire never add up, and a disputed cluster is never promoted.
    """

    if classified.kind != "unconfirmed_claim" or group.disputed:
        return classified
    members = (group.original, *group.republications)
    domains = {m.url.split("/")[2].removeprefix("www.") for m in members if m.url.count("/") >= 2}
    origins = {m.source_id for m in members if sources.get(m.source_id) is not None}
    if len(domains) >= 2 and len(origins) >= 2:
        return classified.model_copy(update={"kind": "verified_news", "confidence": "medium"})
    return classified


def relevant(items: Sequence[Classified]) -> list[Classified]:
    return [c for c in items if c.relevance != "none"]
