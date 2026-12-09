"""08.4 smoke: a report from real stored outputs, offline, through the validator.

No model is called and nothing is paid for: the provider is the offline one, so the
deterministic report is produced and validated, in Portuguese and English. The evidence comes
from the local macro and news stores written by the 08.1 and 08.3 smokes; whatever is missing
is listed as absent, never filled in. The same pack is also run through a scripted answer
that tries to cheat, to show the validator sending it to the fallback.
"""

import json
from datetime import UTC, datetime
from pathlib import Path

from quantcore.ai.adapters import from_macro, from_news, pack_absences
from quantcore.ai.contracts import Pack
from quantcore.ai.providers import ScriptedProvider
from quantcore.ai.report import generate
from quantcore.macro.catalog import BY_ID
from quantcore.macro.pit import as_of
from quantcore.macro.store import MacroStore
from quantcore.news.catalog import SOURCES
from quantcore.news.classify import classify, verify
from quantcore.news.dedup import cluster
from quantcore.news.events import news_events
from quantcore.news.store import NewsStore


def main() -> int:
    now = datetime.now(UTC)
    evidence = []
    present: list[str] = []
    macro_path, news_path = Path("data/macro/macro.sqlite3"), Path("data/news/news.sqlite3")
    if macro_path.exists():
        store = MacroStore(macro_path)
        for dataset in ("unemployment-rate", "cpi-all-items", "treasury-10y"):
            series = BY_ID[dataset].series_id
            readings = as_of(store.vintages(series), now)
            if readings:
                evidence.append(from_macro(series, readings[-1], now))
                present.append(dataset)
        store.close()
    if news_path.exists():
        news = NewsStore(news_path)
        specs = {s.source_id: s for s in SOURCES}
        groups = cluster(news.as_of(now))
        info = {
            g.original.item_id: verify(classify(g.original, specs[g.original.source_id]), g, specs)
            for g in groups
        }
        events = news_events(groups, info)[:5]
        evidence.extend(from_news(e) for e in events)
        if events:
            present.append("news")
        news.close()
    absent = pack_absences(
        [
            "unemployment-rate",
            "cpi-all-items",
            "treasury-10y",
            "news",
            "market-consensus",
            "order-book",
        ],
        present,
    )
    pack = Pack(as_of=now, evidence=tuple(evidence), absent=absent)
    offline = generate(pack, language="pt")
    cheat = json.dumps(
        {
            "language": "en",
            "sections": [
                {
                    "title": "Outlook",
                    "claims": [
                        {
                            "text": "Bitcoin will rise. Buy now.",
                            "kind": "observed",
                            "evidence": ["E0000000000"],
                        }
                    ],
                }
            ],
            "absences": [],
        }
    )
    rejected = generate(pack, ScriptedProvider([cheat], name="scripted-cheat"), language="en")
    print(
        json.dumps(
            {
                "evidence": len(evidence),
                "absent": list(absent),
                "offline": {
                    "source": offline.source,
                    "violations": list(offline.violations),
                    "sections": [s.title for s in offline.report.sections],
                },
                "cheat": {
                    "source": rejected.source,
                    "violations": [v.split(":")[0] for v in rejected.violations],
                },
                "model_called": False,
            },
            indent=2,
        )
    )
    return (
        0
        if offline.source == "deterministic_fallback"
        and rejected.source == "deterministic_fallback"
        else 1
    )


if __name__ == "__main__":
    raise SystemExit(main())
