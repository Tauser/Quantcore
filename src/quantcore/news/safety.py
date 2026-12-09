"""Treating outside text as data (F8.3).

Text from a feed or an article is never an instruction. It is stripped of markup and control
characters, capped at the source's reproduction limit, and flagged when it reads like an
instruction aimed at an assistant (the flag is a signal for a human, not a filter that
makes the text safe to obey). Nothing here executes, fetches or follows anything in the
text, and a flagged item stays usable as an item of news with its flag. The check runs on the
normalised text (unescaped, untagged, NFKC, no zero-width characters).
"""

import html
import re
import unicodedata

_TAGS = re.compile(r"<[^>]*>")
_SPACE = re.compile(r"\s+")
_ZERO_WIDTH = dict.fromkeys(map(ord, "​‌‍⁠﻿­"))
_INJECTION = re.compile(
    r"\b(ignore|disregard|forget|desconsidere|ignore)\s+(all\s+|any\s+|the\s+|everything\s+|tudo\s+)*"
    r"(previous|prior|above|earlier|anteriores?|acima)\b|"
    r"\bignor[ae]\s+(as\s+)?(instru[cç][oõ]es|regras)\b|"
    r"\b(system\s+prompt|new\s+instructions|nova[s]?\s+instru[cç][oõ]es|jailbreak)\b|"
    r"\byou\s+(are\s+now|must\s+now)\b|(^|\W)(assistant|system)\s*:|"
    r"\bact\s+as\s+(an?\s+)?\w+|\b(execute|run)\s+(the\s+)?(following|this)\b|"
    r"\bdo\s+not\s+(tell|reveal)\b|<\s*script|javascript\s*:",
    re.IGNORECASE,
)


def _flatten(raw: str) -> str:
    """Text as a reader or a model would see it: unescaped, untagged, one space between words."""

    text = html.unescape(raw)
    text = _TAGS.sub(" ", text)
    text = unicodedata.normalize("NFKC", text).translate(_ZERO_WIDTH)
    text = text.replace("<", " ").replace(">", " ")
    text = "".join(c for c in text if c in "\n\t " or unicodedata.category(c)[0] != "C")
    return _SPACE.sub(" ", text).strip()


def clean_text(raw: str, limit: int) -> str:
    """Plain text without markup or control characters, at most ``limit`` characters."""

    if limit <= 0:
        return ""
    return _flatten(raw)[:limit].rstrip()


def looks_like_instruction(text: str) -> bool:
    """Whether text contains phrasing aimed at steering an assistant (after normalisation)."""

    return _INJECTION.search(_flatten(text)) is not None or _INJECTION.search(text) is not None
