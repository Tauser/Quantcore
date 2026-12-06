"""Check every official calendar date and trading-hour phrase against its source page.

Network check, outside the default suite. It downloads each source of
``market_calendars_data``, reduces the HTML to text and requires every recorded
``source_text`` (and the hour phrases below) to appear verbatim. The report keeps the
HTTP status, the content hash and the retrieval time, never the page body.

Limits: a phrase such as "Friday, January 1" is matched anywhere on the page, not
in its year column, and holidays the page lists but the calendar omits are not
detected; ``tests/test_intelligence_sessions.py`` checks weekday consistency.
"""

import argparse
import html
import json
import re
from datetime import UTC, datetime
from hashlib import sha256
from pathlib import Path

import httpx

from quantcore.intelligence.market_calendars_data import NYSE, OFFICIAL_CALENDARS, TSE
from quantcore.intelligence.session_calendar import tzdata_version

HOUR_PHRASES = {
    NYSE.sources[0].url: ("9:30 a.m. to 4:00 p.m.", "1:00 p.m."),
    TSE.sources[1].url: ("9:00 am to 11:30 am", "12:30 pm to 3:30 pm"),
}
DATE_SOURCES = {NYSE.exchange: NYSE.sources[0].url, TSE.exchange: TSE.sources[0].url}


def page_text(body: str) -> str:
    body = re.sub(r"(?is)<(script|style)\b.*?</\1>", " ", body)
    text = html.unescape(re.sub(r"(?s)<[^>]+>", " ", body))
    return re.sub(r"\s+", " ", text.replace("\xa0", " "))


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    expected: dict[str, list[str]] = {}
    for calendar in OFFICIAL_CALENDARS:
        url = DATE_SOURCES[calendar.exchange]
        expected.setdefault(url, []).extend(item.source_text for item in calendar.closures)
        expected[url].extend(item.source_text for item in calendar.early_closes)
    for url, phrases in HOUR_PHRASES.items():
        expected.setdefault(url, []).extend(phrases)
    sources: list[dict[str, object]] = []
    headers = {"User-Agent": "Mozilla/5.0 (research calendar check)"}
    with httpx.Client(follow_redirects=True, timeout=30, headers=headers) as client:
        for url, phrases in expected.items():
            retrieved = datetime.now(UTC)
            try:
                response = client.get(url)
            except httpx.HTTPError as exc:
                sources.append({"url": url, "status": None, "error": type(exc).__name__})
                continue
            text = page_text(response.text)
            missing = [phrase for phrase in phrases if phrase not in text]
            sources.append(
                {
                    "url": url,
                    "status": response.status_code,
                    "retrieved_at": retrieved.isoformat(),
                    "sha256": sha256(response.content).hexdigest(),
                    "checked": len(phrases),
                    "missing": missing,
                }
            )
    report = {
        "tzdata": tzdata_version(),
        "sources": sources,
        "ok": all(s["status"] == 200 and not s.get("missing") for s in sources),
    }
    args.output.parent.mkdir(parents=True, exist_ok=True)
    args.output.write_text(json.dumps(report, indent=1) + "\n", encoding="utf-8")
    print(json.dumps(report, indent=1))


if __name__ == "__main__":
    main()
