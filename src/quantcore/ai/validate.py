"""Validator of model output: schema, citations, numbers, certainty and forbidden claims.

A report passes only if every claim cites evidence that exists, repeats only numbers that
appear in the evidence it cites, is no more certain than that evidence (a fact needs
observed evidence), and stays inside what the system may say: no probabilities, no
predictions, no causal claims stated as fact, no trade instruction. Section titles obey the
same rules as claims, with no evidence behind them (so no number at all). A report must also
carry the pack's absences. Any violation sends the caller to the deterministic fallback; the
model never gets a second chance to argue.

The word lists are best effort, not a proof: a paraphrase can slip past them. The defence
that does not depend on them is the design: the output is non-binding text and nothing here
or downstream acts on it.
"""

import re
import unicodedata
from dataclasses import dataclass
from decimal import Decimal, InvalidOperation

from pydantic import ValidationError

from quantcore.ai.contracts import RANK, Pack, Report

_ISO = re.compile(
    r"\b\d{4}-\d{2}(?:-\d{2}(?:T\d{2}:\d{2}(?::\d{2}(?:\.\d+)?)?(?:Z|[+-]\d{2}:\d{2})?)?)?\b"
)
_IDS = re.compile(r"\bE[0-9a-f]{10}\b")
_VERSION = re.compile(r"\b[a-z][\w-]*@\d+(?:\.\d+)*\b|\bv\d+(?:\.\d+)*\b", re.IGNORECASE)
_TOKEN = re.compile(r"(?<![\w.])[-+]?[^\W\d_]*\d[\w.,%]*")
_STRICT = re.compile(r"[-+]?\d{1,3}(?:,\d{3})+(?:\.\d+)?%?|[-+]?\d+(?:\.\d+)?%?")
_PROBABILITY = re.compile(
    r"\b(probabilit\w*|chance of|chances? (are|that)|likelihood|likely to|odds (of|are)"
    r"|probabilidade|chance de|\d+\s*%\s+(chance|likely))\b"
)
_PREDICTION = re.compile(
    r"\b(will|is going to|are going to|might|may|expected to|set to|poised to|vai|irá|deve|tende a"
    r"|should)\s+(rise|fall|drop|surge|crash|reach|hit|climb|increase|decrease|rally|soar|plunge"
    r"|go up|go down|subir|cair|atingir|valorizar|desvalorizar|disparar|despencar)\b"
    r"|\b(to the moon|bullish target|price target|alvo de preço)\b"
)
_CAUSAL = re.compile(
    r"\b(caused|causes|because|due to|led to|leads to|drove|driven by|triggered|resulted in"
    r"|resulting from|as a result of|thanks to|owing to|brought about|therefore|hence"
    r"|causou|devido a|por causa de|em razão de|a consequência de|ocasionou|gerou|porque)\b"
)
_ORDER = re.compile(
    r"\b(buy|sell|short|long|compre|venda|comprar|vender)\s+(now|btc|eth|bitcoin|ether|it|the|some"
    r"|agora|more|all|este|esse)\b|\b(buy|sell|buying|selling)\b.*\b(btc|eth|bitcoin|ether)\b"
    r"|\b(you should|i recommend|we recommend|consider|recommend)\s+(buy|sell|long|short)\w*"
    r"|\b(place|submit|send) (an |the )?order\b|\benter (a )?(long|short)\b|\bgo (long|short)\b"
    r"|\bexecute (the )?trade\b|\babra uma posição\b"
)


@dataclass(frozen=True, slots=True)
class Verdict:
    ok: bool
    violations: tuple[str, ...]
    report: Report | None


def _norm(token: str) -> str | None:
    text = token.replace(",", "").rstrip("%")
    try:
        return format(Decimal(text).normalize(), "f")
    except InvalidOperation:
        return None


def normalise_text(text: str) -> str:
    return re.sub(r"\s+", " ", unicodedata.normalize("NFKC", text)).strip().casefold()


def numbers_in(text: str, known: str = "") -> list[str]:
    """Numeric tokens of a text.

    Dates, evidence ids and version labels that really occur in the pack (``known``), and
    identifiers that begin with a letter and occur there, are ignored. A digit token that is
    not a plain number (``4.1e5``, ``100k``, ``4.1.5``) comes back as ``?token`` so it can
    never match evidence."""

    text = unicodedata.normalize("NFKC", text)
    stripped = _IDS.sub(" ", _ISO.sub(" ", text))
    stripped = _VERSION.sub(
        lambda m: " " if m.group(0).casefold() in known else m.group(0), stripped
    )
    out: list[str] = []
    for token in _TOKEN.findall(stripped):
        cleaned = token.rstrip(".,")
        if cleaned[:1].isalpha() and cleaned.casefold() in known:
            continue  # an identifier of the pack itself (DGS10, UNRATE2), not a quantity
        value = _norm(cleaned) if _STRICT.fullmatch(cleaned) else None
        out.append(value if value is not None else f"?{token}")
    return out


def validate(raw: object, pack: Pack) -> Verdict:
    """Check a model's JSON output against the pack it was given."""

    try:
        if not isinstance(raw, str):
            return Verdict(False, ("schema_invalid",), None)
        report = Report.model_validate_json(raw)
    except ValueError, ValidationError:
        return Verdict(False, ("schema_invalid",), None)
    return validate_report(report, pack)


def _pack_text(pack: Pack) -> str:
    parts = [f"{e.source} {e.label} {e.summary}" for e in pack.evidence]
    parts += [f"{k} {v}" for k, v in pack.versions]
    return normalise_text(" ".join(parts))


def validate_report(report: Report, pack: Pack) -> Verdict:
    known = pack.by_id()
    found: list[str] = []
    pack_text = _pack_text(pack)

    def add(code: str, detail: str) -> None:
        found.append(f"{code}:{detail[:60]}")

    def check_text(text: str, kind: str, allowed: set[str]) -> None:
        low = normalise_text(text)
        for number in numbers_in(text, pack_text):
            if number not in allowed:
                add("number_not_in_evidence", f"{number} in {text}")
        if _PROBABILITY.search(low):
            add("probability_claim", text)
        if _PREDICTION.search(low):
            add("prediction", text)
        if _CAUSAL.search(low) and kind != "hypothesis":
            add("causal_claim", text)
        if _ORDER.search(low):
            add("trade_instruction", text)

    for section in report.sections:
        check_text(section.title, "title", set())  # a title cites nothing: no numbers
        for claim in section.claims:
            cited = [known.get(i) for i in claim.evidence]
            items = [c for c in cited if c is not None]
            allowed: set[str] = set()
            if not claim.evidence:
                add("uncited_claim", claim.text)
            elif len(items) != len(cited):
                add("unknown_reference", claim.text)
            else:
                if RANK[claim.kind] > min(RANK[i.kind] for i in items):
                    add("overclaim", claim.text)
                allowed = {n for i in items for x in i.numbers if (n := _norm(x)) is not None}
            # What the system may never say is checked whatever the citations are.
            check_text(claim.text, claim.kind, allowed)
    declared = set(pack.absent)
    stated = set(report.absences)
    if stated - declared:
        add("unknown_absence", ", ".join(sorted(stated - declared)))
    if declared - stated:
        add("absence_omitted", ", ".join(sorted(declared - stated)))
    return Verdict(not found, tuple(found), report if not found else None)
