"""Validate the complete registry before any project configuration is written."""

import json
import re
from pathlib import Path
from typing import cast

ROOT = Path(__file__).resolve().parents[1]
_IDENTIFIER = re.compile(r"[a-z][a-z0-9_]*", re.ASCII)
_SKILL = re.compile(r"quantcore-[a-z0-9-]+", re.ASCII)
_FIELDS = {"name", "title", "model", "effort", "responsibility", "skill", "dependency"}


def load_catalog() -> list[dict[str, str]]:
    raw: object = json.loads((ROOT / "agents/catalog.json").read_text(encoding="utf-8"))
    if not isinstance(raw, list) or len(raw) != 19:
        raise ValueError("The foundation requires exactly 19 agent roles")
    roles: list[dict[str, str]] = []
    for entry in raw:
        if not isinstance(entry, dict) or set(entry) != _FIELDS:
            raise ValueError("Invalid agent fields")
        if not all(isinstance(value, str) and value.strip() for value in entry.values()):
            raise ValueError("All registry values must be nonempty strings")
        role = cast(dict[str, str], entry)
        if not _IDENTIFIER.fullmatch(role["name"]):
            raise ValueError("Agent names must be ASCII identifiers without path separators")
        if not _SKILL.fullmatch(role["skill"]):
            raise ValueError("Invalid local skill name")
        if role["model"] not in {"gpt-6.2-astra", "gpt-6.2-sol", "gpt-6-luna"}:
            raise ValueError("Model is outside the validated project catalog")
        if role["effort"] not in {"medium", "high", "xhigh"}:
            raise ValueError("Reasoning effort is outside the requested project choices")
        roles.append(role)
    names = {role["name"] for role in roles}
    if len(names) != 19 or any(role["dependency"] not in names for role in roles):
        raise ValueError("Agent names must be unique and dependencies must exist")
    return roles
