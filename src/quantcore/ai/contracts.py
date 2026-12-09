"""Evidence packs and report schema of the interpretation layer.

The layer reads *structured outputs the system already produced* and turns them into
cited text. Every item of evidence has a stable id, a kind (observed, estimate, inference,
hypothesis), numbers kept as exact text, a cutoff and a source. A report is a list of claims,
each citing evidence ids; what the pack lacks is listed in ``absent`` and must be reported
as absent. Nothing here calculates, decides or sends anything.
"""

import hashlib
import json
from typing import Annotated, Literal, Self

from pydantic import BaseModel, ConfigDict, Field, model_validator

from quantcore.domain.ohlcv import UTCTimestamp
from quantcore.news.safety import clean_text

_Frozen = ConfigDict(frozen=True, extra="forbid", strict=True)
type Kind = Literal["observed", "estimate", "inference", "hypothesis"]
type Language = Literal["pt", "en"]
RANK: dict[str, int] = {"observed": 3, "estimate": 2, "inference": 1, "hypothesis": 0}


class Evidence(BaseModel):
    """One citable fact or estimate with its numbers as exact text."""

    model_config = _Frozen

    evidence_id: Annotated[str, Field(pattern=r"^E[0-9a-f]{10}$")]
    kind: Kind
    source: Annotated[str, Field(min_length=1)]
    label: Annotated[str, Field(min_length=1)]
    summary: Annotated[str, Field(min_length=1, max_length=400)]
    numbers: tuple[str, ...] = ()
    as_of: UTCTimestamp
    quality: str | None = None
    contradictions: tuple[str, ...] = ()
    risks: tuple[str, ...] = ()


def make_evidence(
    kind: Kind,
    source: str,
    label: str,
    summary: str,
    as_of: object,
    *,
    numbers: tuple[str, ...] = (),
    quality: str | None = None,
    contradictions: tuple[str, ...] = (),
    risks: tuple[str, ...] = (),
) -> Evidence:
    from quantcore.ai.validate import normalise_text, numbers_in

    allowed = {n for x in numbers for n in numbers_in(x)}
    own = normalise_text(f"{source} {label} {summary}")  # version labels of its own text
    for text in (label, summary, *contradictions, *risks):
        extra = [n for n in numbers_in(text, own) if n not in allowed]
        if extra:
            raise ValueError(f"numbers {extra} in the text are not declared in numbers")
    digest = hashlib.sha256(
        json.dumps([kind, source, label, summary, str(as_of), numbers], sort_keys=True).encode()
    ).hexdigest()
    return Evidence.model_validate(
        {
            "evidence_id": f"E{digest[:10]}",
            "kind": kind,
            "source": source,
            "label": label,
            "summary": summary,
            "numbers": numbers,
            "as_of": as_of,
            "quality": quality,
            "contradictions": contradictions,
            "risks": risks,
        }
    )


class Pack(BaseModel):
    """Everything a report may cite, the cutoff, and what is missing."""

    model_config = _Frozen

    as_of: UTCTimestamp
    evidence: tuple[Evidence, ...]
    absent: tuple[str, ...] = ()
    versions: tuple[tuple[str, str], ...] = ()

    @model_validator(mode="after")
    def validate_pack(self) -> Self:
        ids = [e.evidence_id for e in self.evidence]
        if len(set(ids)) != len(ids):
            raise ValueError("evidence ids are unique")
        if any(e.as_of > self.as_of for e in self.evidence):
            raise ValueError("evidence later than the cutoff cannot be in the pack")
        # Free text that reaches a prompt must already be plain: what the model is shown is
        # then exactly what the validator compares against.
        texts = [*self.absent, *(x for pair in self.versions for x in pair)]
        texts += [e.quality for e in self.evidence if e.quality is not None]
        if any(clean_text(t, 400) != t or not t for t in texts):
            raise ValueError("absences, versions and quality must be plain text without markup")
        return self

    def by_id(self) -> dict[str, Evidence]:
        return {e.evidence_id: e for e in self.evidence}

    def fingerprint(self) -> str:
        return hashlib.sha256(self.model_dump_json().encode()).hexdigest()


class Claim(BaseModel):
    model_config = _Frozen

    text: Annotated[str, Field(min_length=1, max_length=600)]
    kind: Kind
    evidence: tuple[str, ...]


class Section(BaseModel):
    model_config = _Frozen

    title: Annotated[str, Field(min_length=1, max_length=120)]
    claims: tuple[Claim, ...]


class Report(BaseModel):
    """Sections of cited claims plus the absences the pack declared."""

    model_config = _Frozen

    language: Language
    sections: tuple[Section, ...]
    absences: tuple[str, ...] = ()


class Generated(BaseModel):
    """A report with how it was produced; a fallback says why the model's was not used."""

    model_config = _Frozen

    report: Report
    source: Literal["provider", "deterministic_fallback"]
    provider: str
    pack_fingerprint: str
    violations: tuple[str, ...] = ()
    note: str = "interpretation of system outputs; not a signal, not advice, no authority"
