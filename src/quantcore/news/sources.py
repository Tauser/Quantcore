"""Safe adapters: RSS/Atom feeds and the public GDELT DOC API (F8.3).

Read-only. Responses are size-capped, the XML parser refuses DTDs and entities (no billion
laughs, no external entities), dates without a zone are *not* assumed to be UTC (the time
is left unknown and noted), and a feed that gives nothing yields nothing: no item is ever
made up. Text goes through ``clean_text`` and is capped at the source's reproduction limit.
"""

import hashlib
import ipaddress
import re
import xml.etree.ElementTree as ET
from datetime import UTC, datetime
from email.utils import parsedate_to_datetime
from typing import Any
from urllib.parse import urljoin, urlsplit
from xml.parsers import expat

import httpx

from quantcore.news.contracts import Item, SourceSpec
from quantcore.news.dedup import canonical_url
from quantcore.news.safety import clean_text, looks_like_instruction

MAX_BYTES = 2_000_000
USER_AGENT = "quantcore-research/1.0"
GDELT_URL = "https://api.gdeltproject.org/api/v2/doc/doc"


class NewsSourceError(RuntimeError):
    """A feed or API that could not be read safely."""


def _utc(value: str | None) -> tuple[datetime | None, str | None]:
    if not value or not value.strip():
        return None, None
    text = value.strip()
    try:
        moment = parsedate_to_datetime(text)
    except TypeError, ValueError:
        try:
            moment = datetime.fromisoformat(text.replace("Z", "+00:00"))
        except ValueError:
            return None, "unparseable_time"
    if moment.tzinfo is None:
        return None, "time_without_zone_left_unknown"
    return moment.astimezone(UTC), None


def _item(
    spec: SourceSpec,
    *,
    url: str,
    title: str,
    body: str,
    author: str | None,
    published: tuple[datetime | None, str | None],
    updated: tuple[datetime | None, str | None],
    language: str | None,
    now: datetime,
    first_seen: datetime | None = None,
) -> Item | None:
    title_clean = clean_text(title, 300)
    if not title_clean or not url.startswith(("https://", "http://")):
        return None
    excerpt = clean_text(body, spec.reproduce_limit)
    digest = hashlib.sha256(f"{title_clean}\n{clean_text(body, 20_000)}".encode()).hexdigest()
    note = published[1] or updated[1]
    return Item(
        item_id=hashlib.sha256(f"{spec.source_id}|{canonical_url(url)}".encode()).hexdigest()[:32],
        source_id=spec.source_id,
        url=url,
        title=title_clean,
        author=clean_text(author, 120) if author else None,
        published_at=published[0],
        updated_at=updated[0],
        first_seen_at=first_seen,
        collected_at=now,
        available_at=now,
        language=language or spec.language,
        excerpt=excerpt,
        content_hash=digest,
        injection_flag=looks_like_instruction(f"{title} {body}"),
        time_note=note,
    )


def _link(node: ET.Element) -> str:
    """The article URL: the RSS link text or the Atom link that is the alternate page."""

    for child in node:
        if child.tag.rsplit("}", 1)[-1] != "link":
            continue
        rel = child.attrib.get("rel", "alternate")
        href = child.attrib.get("href") or (child.text or "")
        if rel == "alternate" and href.strip():
            return href.strip()
    return ""


def parse_feed(raw: bytes, spec: SourceSpec, now: datetime) -> list[Item]:
    """Items of an RSS 2.0 or Atom document; DTDs and entities are refused outright."""

    if len(raw) > MAX_BYTES:
        raise NewsSourceError("feed too large")

    def refuse(*_args: object) -> None:
        raise NewsSourceError("DTD or entity declarations are not accepted")

    # Refused at the parser, whatever the encoding of the document: no text pre-check can see
    # a DOCTYPE in UTF-16. expat reads it first and only then is the tree built.
    guard = expat.ParserCreate()
    guard.StartDoctypeDeclHandler = refuse
    guard.EntityDeclHandler = refuse
    try:
        guard.Parse(raw, True)
        root = ET.fromstring(raw)
    except expat.ExpatError, ET.ParseError:
        raise NewsSourceError("feed is not well-formed XML") from None
    items: list[Item] = []
    for node in root.iter():
        tag = node.tag.rsplit("}", 1)[-1]
        if tag not in ("item", "entry"):
            continue
        fields = {c.tag.rsplit("}", 1)[-1]: c for c in node}
        link = _link(node)

        def text(name: str, fields: dict[str, ET.Element] = fields) -> str:
            return (fields[name].text or "") if name in fields else ""

        built = _item(
            spec,
            url=link.strip(),
            title=text("title"),
            body=text("description") or text("summary") or text("content"),
            author=text("author") or text("creator") or None,
            published=_utc(text("pubDate") or text("published")),
            updated=_utc(text("updated")),
            language=None,
            now=now,
        )
        if built is not None:
            items.append(built)
    return items


def parse_gdelt(payload: Any, spec: SourceSpec, now: datetime) -> list[Item]:
    """Articles of a GDELT DOC ``artlist``; ``seendate`` is UTC by the API's definition."""

    if not isinstance(payload, dict):
        raise NewsSourceError("unexpected GDELT payload")
    items: list[Item] = []
    for row in payload.get("articles") or []:
        if not isinstance(row, dict):
            continue
        seen = row.get("seendate")
        moment = None
        if isinstance(seen, str) and re.fullmatch(r"\d{8}T\d{6}Z", seen):
            moment = datetime.strptime(seen, "%Y%m%dT%H%M%SZ").replace(tzinfo=UTC)
        built = _item(
            spec,
            url=str(row.get("url", "")),
            title=str(row.get("title", "")),
            body="",
            author=None,
            published=(None, "gdelt_gives_first_seen_not_publication"),
            updated=(None, None),
            first_seen=moment,
            language=str(row["language"]).lower()[:3] if row.get("language") else None,
            now=now,
        )
        if built is not None:
            items.append(built)
    return items


def _public_host(host: str | None) -> bool:
    if not host or host == "localhost" or host.endswith(".localhost"):
        return False
    try:
        address = ipaddress.ip_address(host)
    except ValueError:
        return True  # a name: resolution is the network's concern, the name is not an IP literal
    return address.is_global


def fetch(url: str, *, client: httpx.Client | None = None, redirects: int = 3) -> bytes:
    """GET over https with a size cap; redirects are followed by hand, https and same host only."""

    own = client is None
    http = client or httpx.Client(timeout=20.0, headers={"User-Agent": USER_AGENT})
    try:
        current = url
        origin = urlsplit(url).hostname
        for _ in range(redirects + 1):
            parts = urlsplit(current)
            if parts.scheme != "https" or not _public_host(parts.hostname):
                raise NewsSourceError("only https sources on public hosts are read")
            if parts.hostname != origin:
                raise NewsSourceError("redirected to another host")
            with http.stream("GET", current) as response:
                if response.status_code in (301, 302, 303, 307, 308):
                    target = response.headers.get("location", "")
                    current = urljoin(current, target)
                    continue
                if response.status_code != 200:
                    raise NewsSourceError(f"source answered {response.status_code}")
                body = bytearray()
                for chunk in response.iter_bytes():
                    body.extend(chunk)
                    if len(body) > MAX_BYTES:
                        raise NewsSourceError("response too large")
                return bytes(body)
        raise NewsSourceError("too many redirects")
    except httpx.HTTPError as exc:
        raise NewsSourceError(type(exc).__name__) from None
    finally:
        if own:
            http.close()
