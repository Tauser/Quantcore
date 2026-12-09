"""Declared news sources, qualified by reading them (F8.3).

Official and regulator feeds are primary: they are the party speaking. GDELT is an
aggregator of third-party articles: metadata only (title, URL, time seen), no text, and every
item from it is an unconfirmed claim until independent sources agree. Licences are stated
conservatively: where rights are unclear the reproduction limit is zero. Licensed news
vendors are not contracted and not listed as qualified.
"""

from quantcore.news.contracts import SourceSpec

_GOV = "public government publication; excerpt kept short with attribution, no redistribution"

SOURCES: tuple[SourceSpec, ...] = (
    SourceSpec(
        source_id="sec-press",
        name="U.S. Securities and Exchange Commission - press releases",
        kind="regulator",
        url="https://www.sec.gov/news/pressreleases.rss",
        language="en",
        license_note=_GOV,
        reproduce_limit=280,
        attribution="Source: SEC.gov",
    ),
    SourceSpec(
        source_id="fed-press",
        name="Federal Reserve Board - press releases",
        kind="official",
        url="https://www.federalreserve.gov/feeds/press_all.xml",
        language="en",
        license_note=_GOV,
        reproduce_limit=280,
        attribution="Source: Board of Governors of the Federal Reserve System",
    ),
    SourceSpec(
        source_id="ecb-press",
        name="European Central Bank - press releases",
        kind="official",
        url="https://www.ecb.europa.eu/rss/press.html",
        language="en",
        license_note="ECB reuse policy: attribution required; excerpt kept short",
        reproduce_limit=280,
        attribution="Source: European Central Bank",
    ),
    SourceSpec(
        source_id="gdelt-doc",
        name="GDELT DOC 2.0 article list",
        kind="aggregator",
        url="https://api.gdeltproject.org/api/v2/doc/doc",
        license_note="GDELT open data: metadata only here; third-party article text is not kept",
        reproduce_limit=0,
        attribution="Source: The GDELT Project; articles belong to their publishers",
    ),
)
BY_ID = {s.source_id: s for s in SOURCES}
