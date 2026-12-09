"""Qualification of a news source by reading it (F8.3)."""

from collections.abc import Callable
from datetime import datetime

from quantcore.news.contracts import Item, SourceSpec
from quantcore.news.sources import NewsSourceError, parse_feed


def qualify_feed(
    spec: SourceSpec, read: Callable[[str], bytes], now: datetime
) -> tuple[str, list[str], list[Item]]:
    """Read a feed once: it qualifies only if it parses safely and yields dated, linked items.

    A feed whose items carry no usable publication time still qualifies as *current* content
    but is reported (``items_without_time``); a feed that cannot be read or parsed does not
    qualify and yields nothing.
    """

    try:
        items = parse_feed(read(spec.url), spec, now)
    except NewsSourceError as exc:
        return "unqualified", [f"read_failed:{exc}"], []
    if not items:
        return "unqualified", ["no_items"], []
    reasons = [f"items:{len(items)}"]
    without_time = sum(1 for i in items if i.published_at is None)
    if without_time:
        reasons.append(f"items_without_time:{without_time}")
    if any(i.injection_flag for i in items):
        reasons.append("items_flagged_instruction_like")
    reasons.append(f"license:{spec.license_note}")
    return "qualified", reasons, items
