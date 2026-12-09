"""Report generation: provider first, deterministic fallback always available (F8.4).

``generate`` never raises because of a model. It builds the prompt, calls the provider under
a timeout and a size limit, validates the answer, and returns the model's report only if it
passes. In every other case (no provider, timeout, failure, oversize, any violation) it
returns the deterministic report, which restates the evidence exactly and says why the model
was not used. Logs carry the provider name, sizes and violation codes, never content.
"""

import logging

from quantcore.ai.contracts import Claim, Evidence, Generated, Language, Pack, Report, Section
from quantcore.ai.prompt import build_prompt
from quantcore.ai.providers import OfflineProvider, Provider, ProviderError, call_with_timeout
from quantcore.ai.redact import redact
from quantcore.ai.validate import validate

LOGGER = logging.getLogger("quantcore.ai")
TITLES = {
    "pt": {
        "observed": "Fatos observados",
        "estimate": "Estimativas",
        "inference": "Inferências",
        "hypothesis": "Hipóteses",
        "contradictions": "Contradições",
        "risks": "Riscos",
    },
    "en": {
        "observed": "Observed facts",
        "estimate": "Estimates",
        "inference": "Inferences",
        "hypothesis": "Hypotheses",
        "contradictions": "Contradictions",
        "risks": "Risks",
    },
}


def _claim(e: Evidence, text: str | None = None) -> Claim:
    return Claim(text=text or f"{e.label}: {e.summary}", kind=e.kind, evidence=(e.evidence_id,))


def deterministic_report(pack: Pack, language: Language = "pt") -> Report:
    """The evidence restated, grouped by certainty, with contradictions, risks and absences.

    Built only from the pack, so it passes the validator by construction. It carries no
    interpretation beyond grouping; that is its job.
    """

    names = TITLES[language]
    sections: list[Section] = []
    for kind in ("observed", "estimate", "inference", "hypothesis"):
        claims = tuple(_claim(e) for e in pack.evidence if e.kind == kind)
        if claims:
            sections.append(Section(title=names[kind], claims=claims))
    contradictions = tuple(_claim(e, c) for e in pack.evidence for c in e.contradictions)
    if contradictions:
        sections.append(Section(title=names["contradictions"], claims=contradictions))
    risks = tuple(_claim(e, r) for e in pack.evidence for r in e.risks)
    if risks:
        sections.append(Section(title=names["risks"], claims=risks))
    return Report(language=language, sections=tuple(sections), absences=pack.absent)


def generate(
    pack: Pack,
    provider: Provider | None = None,
    *,
    language: Language = "pt",
    max_tokens: int = 1500,
    timeout: float = 20.0,
) -> Generated:
    provider = provider or OfflineProvider()
    name = str(getattr(provider, "name", "unknown"))[:60]
    fingerprint = pack.fingerprint()

    def fallback(reasons: tuple[str, ...]) -> Generated:
        LOGGER.info(
            "ai_report_fallback",
            extra={"fields": {"provider": name, "reasons": [r.split(":")[0] for r in reasons]}},
        )
        return Generated(
            report=deterministic_report(pack, language),
            source="deterministic_fallback",
            provider=name,
            pack_fingerprint=fingerprint,
            violations=reasons,
        )

    prompt = build_prompt(pack, language)
    try:
        raw = call_with_timeout(provider, prompt, max_tokens=max_tokens, timeout=timeout)
    except ProviderError as exc:
        return fallback((f"provider_unavailable:{exc}",))
    if not isinstance(raw, str):
        return fallback(("provider_returned_non_text",))
    if len(raw) > max_tokens * 6:
        return fallback(("response_too_long",))
    verdict = validate(redact(raw), pack)
    if not verdict.ok or verdict.report is None:
        return fallback(verdict.violations)
    LOGGER.info(
        "ai_report_accepted",
        extra={"fields": {"provider": name, "response_chars": len(raw)}},
    )
    return Generated(
        report=verdict.report,
        source="provider",
        provider=name,
        pack_fingerprint=fingerprint,
    )
