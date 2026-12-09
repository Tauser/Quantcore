"""Duplicates, republications, versions and corrections (F8.3).

The same URL is one item with versions; a changed body is a new version that supersedes the
old one and is marked a correction when the update time moves or the text says so. Different
URLs about the same event are a *cluster*: the original is the earliest published (earliest
collected when no publication time is known), the rest are republications that never count
as extra confirmation unless they come from independent sources. Clusters whose items
disagree are marked ``disputed``; nothing is merged away.
"""

import re
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import datetime, timedelta
from urllib.parse import parse_qsl, urlencode, urlsplit, urlunsplit

from quantcore.news.contracts import Item

_TRACKING = re.compile(r"^(utm_|fbclid|gclid|mc_|ref$|source$)", re.IGNORECASE)
_STOP = frozenset({"the", "a", "an", "of", "to", "in", "on", "for", "and", "as", "at", "is", "by"})
_DENIAL_WORDS = frozenset(
    {
        "denies",
        "denied",
        "refutes",
        "refuted",
        "false",
        "fake",
        "debunk",
        "retracts",
        "rumour",
        "rumor",
    }
)
_DENIAL = re.compile(
    r"\b(denies|denied|refutes|refuted|false|fake|not true|debunk|retracts?|rumou?r)\b",
    re.IGNORECASE,
)


_OPPOSITES = (
    (
        {
            "approve",
            "approves",
            "approved",
            "allow",
            "allows",
            "raise",
            "raises",
            "hike",
            "hikes",
            "win",
            "wins",
            "launch",
            "launches",
        },
        {
            "reject",
            "rejects",
            "rejected",
            "deny",
            "denies",
            "ban",
            "bans",
            "banned",
            "cut",
            "cuts",
            "lose",
            "loses",
            "halt",
            "halts",
            "cancel",
            "cancels",
        },
    ),
)


def _denied(group: Sequence[Item]) -> bool:
    flags = [bool(_DENIAL.search(i.title)) for i in group]
    return any(flags) and not all(flags)


def _opposed(group: Sequence[Item]) -> bool:
    """Members whose titles take opposite sides of a pair like approve/reject."""

    words = [set(re.findall(r"[a-z]+", i.title.lower())) for i in group]
    return any(
        any(w & left for w in words) and any(w & right for w in words) for left, right in _OPPOSITES
    )


def canonical_url(url: str) -> str:
    parts = urlsplit(url.strip())
    query = urlencode([(k, v) for k, v in parse_qsl(parts.query) if not _TRACKING.match(k)])
    path = parts.path.rstrip("/") or "/"
    return urlunsplit((parts.scheme.lower(), parts.netloc.lower(), path, query, ""))


def title_tokens(title: str) -> frozenset[str]:
    parts = re.split(r"\s[-|–—]\s", title)
    # Only a short *last* segment is a publisher tag (" - Reuters"); a leading one is content.
    leading = " - ".join(parts[:-1])
    head = (
        leading
        if len(parts) > 1 and len(parts[-1].split()) <= 2 and len(leading.split()) >= 3
        else title
    )
    words = re.findall(r"[a-z0-9áéíóúâêôãõçà]+", head.lower())
    # Denial words are left out of the comparison: "X denies the report" is about the same
    # event as "the report", and the disagreement is what ``cluster`` then flags.
    return frozenset(w for w in words if w not in _STOP and w not in _DENIAL_WORDS and len(w) > 1)


def similarity(a: str, b: str) -> float:
    x, y = title_tokens(a), title_tokens(b)
    return 0.0 if not x or not y else len(x & y) / len(x | y)


def is_correction(old: Item, new: Item) -> bool:
    moved = new.updated_at is not None and (
        old.updated_at is None or new.updated_at > old.updated_at
    )
    return moved or bool(
        re.search(r"\b(correction|corrected|updated|retraction)\b", new.title, re.I)
    )


@dataclass(frozen=True, slots=True)
class Cluster:
    original: Item
    republications: tuple[Item, ...]
    independent_sources: int
    disputed: bool


def _when(item: Item) -> datetime:
    return item.published_at or item.first_seen_at or item.collected_at


def cluster(
    items: Sequence[Item], *, threshold: float = 0.7, window: timedelta = timedelta(hours=72)
) -> list[Cluster]:
    """Group latest versions of items about one event; the earliest is the original."""

    ordered = sorted(items, key=lambda i: (_when(i), i.item_id))
    groups: list[list[Item]] = []
    for item in ordered:
        for group in groups:
            # Compared with every member, so the result does not hinge on which came first.
            if any(
                canonical_url(item.url) == canonical_url(m.url)
                or (
                    abs(_when(item) - _when(m)) <= window
                    and similarity(item.title, m.title) >= threshold
                )
                for m in group
            ):
                group.append(item)
                break
        else:
            groups.append([item])
    out: list[Cluster] = []
    for group in groups:
        sources = {i.source_id for i in group}
        disputed = _denied(group) or _opposed(group)
        out.append(Cluster(group[0], tuple(group[1:]), len(sources), disputed))
    return out
