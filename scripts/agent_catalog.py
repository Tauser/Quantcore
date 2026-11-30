"""Validate the complete registry before any project configuration is written."""

import json
import re
from pathlib import Path
from typing import cast

ROOT = Path(__file__).resolve().parents[1]
_IDENTIFIER = re.compile(r"[a-z][a-z0-9_]*", re.ASCII)
_SKILL = re.compile(r"quantcore-[a-z0-9-]+", re.ASCII)
_FIELDS = {"name", "title", "model", "effort", "responsibility", "skill", "dependency"}
DEFAULT_MODEL = "gpt-6.2-sol"
DEFAULT_EFFORT = "medium"
MAX_SUBAGENTS = 2
MAX_DEPTH = 1
MODEL_EFFORTS = {
    DEFAULT_MODEL: {DEFAULT_EFFORT},
    "gpt-6-luna": {"low"},
    "gpt-6.2-astra": {"high", "xhigh"},
}


def load_catalog() -> list[dict[str, str]]:
    raw: object = json.loads((ROOT / "agents/catalog.json").read_text(encoding="utf-8"))
    if not isinstance(raw, list) or not raw:
        raise ValueError("The registry must contain at least one agent role")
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
        if role["effort"] not in MODEL_EFFORTS.get(role["model"], set()):
            raise ValueError("Model/effort pair is outside the validated harness policy")
        if role["effort"] == "xhigh" and role["name"] != "independent_reviewer":
            raise ValueError("Astra/xhigh is reserved for justified critical audits")
        if role["name"] == "project_manager" and (role["model"], role["effort"]) != (
            DEFAULT_MODEL,
            DEFAULT_EFFORT,
        ):
            raise ValueError("Coordinator profile must match the harness defaults")
        roles.append(role)
    names = {role["name"] for role in roles}
    if len(names) != len(roles) or any(role["dependency"] not in names for role in roles):
        raise ValueError("Agent names must be unique and dependencies must exist")
    return roles
