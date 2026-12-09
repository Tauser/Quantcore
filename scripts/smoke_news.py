"""08.3 smoke: qualify the declared news sources by reading them and classify what they give.

Online and explicit, read-only, no key. Each official feed is read once; GDELT is queried
once for recent Bitcoin and regulation articles (metadata only). Items go through the safe
parser, the store (``data/news``, git-ignored), deduplication, classification and the EH-06
event view. Nothing is written back and nothing in the text is obeyed; items that read like
instructions are counted. No sentiment is reported as a result (the model is not evaluated).
"""

import argparse
import json
import time
from collections import Counter
from datetime import UTC, datetime
from pathlib import Path
from urllib.parse import urlencode

from quantcore.news.catalog import BY_ID, SOURCES
from quantcore.news.classify import classify, verify
from quantcore.news.dedup import cluster
from quantcore.news.events import news_events
from quantcore.news.qualify import qualify_feed
from quantcore.news.sources import GDELT_URL, NewsSourceError, fetch, parse_gdelt
from quantcore.news.store import NewsStore


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--store", type=Path, default=Path("data/news/news.sqlite3"))
    parser.add_argument("--out", type=Path, default=Path(".artifacts/phase8.3/smoke-news.json"))
    args = parser.parse_args()
    now = datetime.now(UTC)
    store = NewsStore(args.store)
    report: dict[str, object] = {"checked_at": now.isoformat(), "sources": {}}
    sources: dict[str, object] = {}
    items = []
    for spec in SOURCES:
        if spec.source_id == "gdelt-doc":
            continue
        status, reasons, found = qualify_feed(spec, fetch, now)
        store.set_source(spec, status, reasons, now)
        sources[spec.source_id] = {"status": status, "reasons": reasons[:4]}
        items.extend(found)
        time.sleep(1)
    gdelt = BY_ID["gdelt-doc"]
    query = urlencode(
        {
            "query": '(bitcoin OR "crypto regulation" OR "SEC crypto") sourcelang:english',
            "mode": "artlist",
            "maxrecords": 60,
            "format": "json",
            "timespan": "12h",
        }
    )
    try:
        found = parse_gdelt(json.loads(fetch(f"{GDELT_URL}?{query}")), gdelt, now)
        store.set_source(
            gdelt, "qualified" if found else "unqualified", [f"items:{len(found)}"], now
        )
        sources["gdelt-doc"] = {
            "status": "qualified" if found else "unqualified",
            "items": len(found),
        }
        items.extend(found)
    except (NewsSourceError, ValueError) as exc:
        store.set_source(gdelt, "unqualified", [f"read_failed:{exc}"], now)
        sources["gdelt-doc"] = {"status": "unqualified", "reason": str(exc)}
    report["sources"] = sources
    outcomes = Counter(store.add(i) for i in items)
    latest = store.as_of(now)
    specs = {s.source_id: s for s in SOURCES}
    groups = cluster(latest)
    info = {}
    for group in groups:
        classified = classify(group.original, specs[group.original.source_id])
        info[group.original.item_id] = verify(classified, group, specs)
    events = news_events(groups, info)
    report |= {
        "items": len(latest),
        "store_outcomes": dict(outcomes),
        "injection_flagged": sum(i.injection_flag for i in latest),
        "without_publication_time": sum(i.published_at is None for i in latest),
        "clusters": len(groups),
        "clusters_with_republications": sum(bool(g.republications) for g in groups),
        "disputed_clusters": sum(g.disputed for g in groups),
        "kinds": dict(Counter(c.kind for c in info.values())),
        "relevance": dict(Counter(c.relevance for c in info.values())),
        "events_for_eh06": len(events),
        "event_types": dict(Counter(t for e in events for t in e.event_types)),
        "excerpt_max_chars": max((len(i.excerpt) for i in latest), default=0),
    }
    args.out.parent.mkdir(parents=True, exist_ok=True)
    args.out.write_text(json.dumps(report, indent=2, default=str) + "\n", encoding="utf-8")
    print(json.dumps(report, indent=2, default=str))
    store.close()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
