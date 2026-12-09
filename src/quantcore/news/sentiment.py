"""Estimated sentiment: a versioned model with a declared evaluation, not a fact (F8.3).

``lexicon-1`` counts words from two small hand-written lists. It is a baseline, not a
validated model: until it is evaluated on a labelled set it carries ``not_evaluated`` and
every score says so. An evaluation reports its sample size and accuracy and keeps the small
sample label. A score is an estimate about wording, never about the market.
"""

from collections.abc import Sequence
from dataclasses import dataclass

MODEL_VERSION = "lexicon-1"
POSITIVE = frozenset(
    {
        "approval",
        "approved",
        "adoption",
        "growth",
        "gain",
        "gains",
        "surge",
        "record",
        "partnership",
        "recover",
        "aprovação",
    }
)
NEGATIVE = frozenset(
    {
        "hack",
        "hacked",
        "exploit",
        "ban",
        "lawsuit",
        "bankrupt",
        "bankruptcy",
        "crash",
        "fraud",
        "default",
        "sanction",
        "suspended",
        "queda",
        "falência",
    }
)


@dataclass(frozen=True, slots=True)
class Evaluation:
    n: int
    accuracy: float | None
    status: str


def score(text: str) -> float:
    words = [w.strip(".,;:!?()[]\"'").lower() for w in text.split()]
    pos = sum(w in POSITIVE for w in words)
    neg = sum(w in NEGATIVE for w in words)
    return 0.0 if pos + neg == 0 else (pos - neg) / (pos + neg)


def label(value: float) -> str:
    return "positive" if value > 0.2 else "negative" if value < -0.2 else "neutral"


def evaluate(labelled: Sequence[tuple[str, str]], *, min_n: int = 100) -> Evaluation:
    """Accuracy of ``label(score(text))`` against human labels; small samples say so."""

    if not labelled:
        return Evaluation(0, None, "not_evaluated")
    hits = sum(label(score(text)) == truth for text, truth in labelled)
    status = "evaluated" if len(labelled) >= min_n else "evaluated_small_sample"
    return Evaluation(len(labelled), hits / len(labelled), status)
