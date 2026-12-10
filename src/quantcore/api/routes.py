"""Versioned read-only routes. No route creates, changes or sends an order.

Handlers that read stores are plain functions, so the server runs them in its thread pool
and a heavy query never blocks the event loop. Timestamps are UTC ISO 8601 and exact
decimals are strings. Collections are paginated and capped.
"""

from datetime import datetime
from decimal import Decimal
from typing import Annotated, Any, Literal

from fastapi import APIRouter, Query
from pydantic import BaseModel, Field

from quantcore.ai.contracts import Pack, make_evidence
from quantcore.ai.report import generate
from quantcore.api.errors import invalid, not_found, unavailable
from quantcore.api.sources import MAX_LIMIT, SERIES_PART, Sources
from quantcore.context.assemble import assemble
from quantcore.macro.catalog import BY_ID, DATASETS
from quantcore.macro.pit import as_of as pit_as_of
from quantcore.macro.store import MacroStore
from quantcore.news.catalog import BY_ID as NEWS_SOURCES
from quantcore.news.store import NewsStore
from quantcore.onchain.chain import ChainStore
from quantcore.onchain.metrics import halving_info, hashrate_estimate, header_intervals
from quantcore.risk.contracts import RiskPolicy
from quantcore.strategy.catalog import CATALOG
from quantcore.validation.registry import ModelRegistry, RegistryError

Limit = Annotated[int, Query(ge=1, le=MAX_LIMIT)]


class HealthResponse(BaseModel):
    """Process liveness."""

    status: Literal["ok"] = "ok"


class DatasetState(BaseModel):
    name: str
    available: bool
    note: str


class Page(BaseModel):
    items: list[dict[str, Any]]
    next_cursor: str | None = None
    as_of: datetime
    note: str = Field(default="", description="point-in-time and licence limits of the page")


def _decimal(value: object) -> object:
    return str(value) if isinstance(value, Decimal) else value


_NOTES = {
    "candles": "final candles only; as-of filters by candle end time, not by collection time",
    "macro": "point-in-time by vintage; a value is usable from the day after its vintage",
    "onchain": "observed canonical chain of one explorer; mempool figures are not global",
    "news": "titles, links and excerpts within each source's reproduction limit",
    "paper": "simulated account; never real money",
    "experiments": "model registry verdicts; none approves live trading",
    "trades": "not served: no licensed trade dataset is persisted",
    "book": "not served: no book history is persisted",
    "derivatives": "not served: USD-M data is research only (ADR 0008)",
}


def build_router(sources: Sources) -> APIRouter:
    router = APIRouter()

    @router.get("/health")
    async def health() -> HealthResponse:
        return HealthResponse()

    @router.get("/ready")
    def ready() -> list[DatasetState]:
        """Which datasets can be served now, one by one."""

        return [
            DatasetState(name=name, available=flag, note=_NOTES[name])
            for name, flag in sources.availability().items()
        ]

    @router.get("/catalog")
    def catalog() -> dict[str, object]:
        return {
            "datasets": [d.model_dump() for d in ready()],
            "macro": [d.dataset_id for d in DATASETS],
            "news_sources": [
                {"source_id": s.source_id, "attribution": s.attribution}
                for s in NEWS_SOURCES.values()
            ],
            "strategies": [c.definition.name for c in CATALOG],
        }

    for dataset in ("trades", "book", "derivatives"):

        def refuse(name: str = dataset) -> None:
            raise unavailable(name, _NOTES[name])

        router.add_api_route(f"/{dataset}", refuse, methods=["GET"])

    # --------------------------------------------------------------- candles

    def _series(venue: str, market: str, symbol: str, timeframe: str) -> tuple[str, str, str, str]:
        for part in (venue, market, timeframe, *symbol.split("-")):
            if not SERIES_PART.fullmatch(part):
                raise invalid("series identifiers are plain words")
        if symbol.count("-") != 1:
            raise invalid("symbol is BASE-QUOTE")
        return venue, market, symbol.replace("-", "/"), timeframe

    @router.get("/candles/{venue}/{market}/{symbol}/{timeframe}")
    def candles(
        venue: str,
        market: str,
        symbol: str,
        timeframe: str,
        limit: Limit = 100,
        cursor: str | None = None,
        as_of: datetime | None = None,
    ) -> Page:
        cutoff = sources.utc(as_of)
        items, nxt = sources.candle_page(
            _series(venue, market, symbol, timeframe), limit=limit, cursor=cursor, as_of=cutoff
        )
        return Page(items=list(items), next_cursor=nxt, as_of=cutoff, note=_NOTES["candles"])

    @router.get("/quality/candles/{venue}/{market}/{symbol}/{timeframe}")
    def candle_quality(venue: str, market: str, symbol: str, timeframe: str) -> dict[str, object]:
        return sources.candle_quality(_series(venue, market, symbol, timeframe))

    # ----------------------------------------------------------------- macro

    @router.get("/macro/{dataset_id}")
    def macro(dataset_id: str, limit: Limit = 100, as_of: datetime | None = None) -> Page:
        spec = BY_ID.get(dataset_id)
        if spec is None:
            raise not_found("macro dataset")
        cutoff = sources.utc(as_of)
        store = MacroStore(sources.macro_path(), read_only=True)
        try:
            readings = pit_as_of(store.vintages(spec.series_id), cutoff)
        finally:
            store.close()
        items = [
            {
                "period": r.period.isoformat(),
                "value": _decimal(r.value),
                "vintage": r.vintage.isoformat(),
                "kind": r.kind,
                "known_at": r.known_at,
                "unit": spec.unit,
                "role": spec.role,
            }
            for r in readings[-limit:]
        ]
        return Page(items=items, as_of=cutoff, note=_NOTES["macro"])

    # --------------------------------------------------------------- onchain

    @router.get("/onchain/blocks")
    def blocks(limit: Limit = 50, as_of: datetime | None = None) -> Page:
        cutoff = sources.utc(as_of)
        store = ChainStore(sources.onchain_path(), read_only=True)
        try:
            chain = store.chain(cutoff)[-limit:]
        finally:
            store.close()
        items = [
            {
                "height": b.header.height,
                "hash": b.header.block_hash,
                "header_time": b.header.header_time,
                "observed_at": b.observed_at,
                "difficulty": b.header.difficulty,
                "source": b.source,
            }
            for b in chain
        ]
        return Page(items=items, as_of=cutoff, note=_NOTES["onchain"])

    @router.get("/onchain/metrics")
    def chain_metrics(as_of: datetime | None = None) -> dict[str, object]:
        cutoff = sources.utc(as_of)
        store = ChainStore(sources.onchain_path(), read_only=True)
        try:
            chain = store.chain(cutoff)
        finally:
            store.close()
        if not chain:
            raise unavailable("onchain", "no block was observed by this instant")
        top = chain[-1].header
        info = halving_info(top.height)
        stats = header_intervals(chain)
        return {
            "as_of": cutoff,
            "tip_height": top.height,
            "hashrate_estimate_hs": hashrate_estimate(top.difficulty),
            "blocks_to_halving": info.blocks_remaining,
            "interval_mean_seconds": stats.mean_seconds,
            "intervals_non_positive": stats.non_positive,
            "note": _NOTES["onchain"] + "; hashrate is an estimate from difficulty",
        }

    # ------------------------------------------------------------------ news

    @router.get("/news")
    def news(limit: Limit = 50, as_of: datetime | None = None) -> Page:
        cutoff = sources.utc(as_of)
        store = NewsStore(sources.news_path(), read_only=True)
        try:
            found = store.as_of(cutoff)[-limit:]
        finally:
            store.close()
        items = [
            {
                "item_id": i.item_id,
                "title": i.title,
                "url": i.url,
                "excerpt": i.excerpt,
                "source": i.source_id,
                "attribution": NEWS_SOURCES[i.source_id].attribution
                if i.source_id in NEWS_SOURCES
                else None,
                "published_at": i.published_at,
                "available_at": i.available_at,
                "instruction_like": i.injection_flag,
            }
            for i in found
        ]
        return Page(items=items, as_of=cutoff, note=_NOTES["news"])

    # ------------------------------------------------------ strategies and risk

    @router.get("/strategies")
    def strategies() -> list[dict[str, object]]:
        return [
            {
                "name": c.definition.name,
                "version": c.definition.version,
                "family": c.definition.family,
                "description": c.definition.description,
                "maturity": c.definition.maturity,
            }
            for c in CATALOG
        ]

    @router.get("/risk/policy")
    def risk_policy() -> dict[str, object]:
        policy = RiskPolicy()
        return {
            "simulation_only": True,
            "policy": policy.model_dump(mode="json"),
            "fingerprint": policy.fingerprint(),
        }

    @router.get("/experiments")
    def experiments() -> list[dict[str, object]]:
        path = sources.registry
        if path is None or not path.is_file():
            raise unavailable("experiments", "no model registry is configured")
        try:
            registry = ModelRegistry(path)
        except RegistryError:
            raise unavailable("experiments", "the registry fails verification") from None
        return [
            {
                "model_id": e.model_id,
                "version": e.version,
                "status": e.status,
                "at": e.at,
                "reason": e.reason,
            }
            for e in registry.events
        ]

    # ----------------------------------------------------------------- paper

    @router.get("/paper/accounts")
    def accounts() -> list[str]:
        return sources.paper_accounts()

    @router.get("/paper/accounts/{account}")
    def account(account: str) -> dict[str, object]:
        return sources.paper_status(account)

    @router.get("/paper/accounts/{account}/events")
    def account_events(
        account: str, cursor: Annotated[int, Query(ge=0, le=2**62)] = 0, limit: Limit = 100
    ) -> dict[str, object]:
        events, tip = sources.paper_events(account, cursor, limit)
        return {
            "events": events,
            "tip": tip,
            "next_cursor": events[-1]["seq"] if events else cursor,
        }

    # ------------------------------------------------------- context and reports

    @router.get("/context/{asset}")
    def context(asset: Literal["BTC"], as_of: datetime | None = None) -> dict[str, object]:
        cutoff = sources.utc(as_of)
        result, absent = assemble(
            asset, cutoff, macro=sources.macro, onchain=sources.onchain, news=sources.news
        )
        return {"assessment": result.model_dump(mode="json"), "absent": list(absent)}

    @router.get("/reports/context/{asset}")
    def report(
        asset: Literal["BTC"],
        language: Literal["pt", "en"] = "pt",
        as_of: datetime | None = None,
    ) -> dict[str, object]:
        cutoff = sources.utc(as_of)
        result, absent = assemble(
            asset, cutoff, macro=sources.macro, onchain=sources.onchain, news=sources.news
        )
        evidence = make_evidence(
            "estimate",
            "context:fusion-context/v1",
            f"Contextual reading of {asset}",
            f"reading {result.reading}; families covered {', '.join(result.covered) or 'none'}; "
            f"event risk {result.event_risk}",
            cutoff,
            quality="declared conventions, unvalidated",
        )
        generated = generate(
            Pack(as_of=cutoff, evidence=(evidence,), absent=absent), language=language
        )
        return generated.model_dump(mode="json")

    return router
