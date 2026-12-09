"""Contracts of the news layer.

An item keeps four times apart: ``published_at`` and ``updated_at`` (what the source
claims, possibly absent: never invented), ``collected_at`` (when this system read it) and
``available_at`` (the first moment a consumer could use it: the collection, never the
claimed publication). The text kept is an *excerpt* capped by the source's reproduction
limit; the full body is never stored. Everything from outside is data: it is cleaned,
flagged when it reads like an instruction, and never executed or obeyed.
"""

from typing import Annotated, Literal, Self

from pydantic import BaseModel, ConfigDict, Field, model_validator

from quantcore.domain.ohlcv import UTCTimestamp

_Frozen = ConfigDict(frozen=True, extra="forbid", strict=True)
Text = Annotated[str, Field(min_length=1)]

type SourceKind = Literal[
    "official", "regulator", "exchange", "protocol", "issuer", "aggregator", "rss", "licensed"
]
type Trust = Literal["primary", "secondary"]
type EvidenceKind = Literal[
    "primary_statement", "verified_news", "unconfirmed_claim", "interpretation"
]
type Confidence = Literal["high", "medium", "low"]
type SourceStatus = Literal["qualified", "unqualified"]

PRIMARY_KINDS: frozenset[str] = frozenset(
    {"official", "regulator", "exchange", "protocol", "issuer"}
)


class SourceSpec(BaseModel):
    """A source as declared: what it is, its licence, how much text may be kept."""

    model_config = _Frozen

    source_id: Text
    name: Text
    kind: SourceKind
    url: Text
    language: str | None = None
    license_note: Text
    reproduce_limit: Annotated[int, Field(ge=0, le=2000)] = 0
    attribution: Text
    opinion: bool = False

    @model_validator(mode="after")
    def validate_source(self) -> Self:
        if not self.url.startswith("https://"):
            raise ValueError("sources are https URLs")
        return self

    @property
    def trust(self) -> Trust:
        return "primary" if self.kind in PRIMARY_KINDS else "secondary"


class Item(BaseModel):
    """One version of one item as one source gave it."""

    model_config = _Frozen

    item_id: Text
    source_id: Text
    url: Text
    title: Text
    author: str | None = None
    published_at: UTCTimestamp | None = None
    updated_at: UTCTimestamp | None = None
    first_seen_at: UTCTimestamp | None = None
    collected_at: UTCTimestamp
    available_at: UTCTimestamp
    language: str | None = None
    excerpt: str = ""
    content_hash: Text
    version: Annotated[int, Field(ge=1)] = 1
    supersedes: str | None = None
    injection_flag: bool = False
    time_note: str | None = None

    @model_validator(mode="after")
    def validate_item(self) -> Self:
        if self.available_at < self.collected_at:
            raise ValueError("an item is available once collected, not before")
        return self


class Classified(BaseModel):
    """Classification of an item: ordinal relevance and a coarse confidence, no probability."""

    model_config = _Frozen

    item_id: Text
    taxonomy_version: Text
    event_types: tuple[str, ...]
    assets: tuple[str, ...]
    entities: tuple[str, ...]
    relevance: Literal["none", "low", "medium", "high"]
    confidence: Confidence
    kind: EvidenceKind
    sentiment: float | None = None
    sentiment_model: str | None = None
    sentiment_status: str | None = None
