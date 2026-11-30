"""Check local TOML definitions and referenced skills without using account secrets."""

import tomllib
from pathlib import Path

from agent_catalog import load_catalog

ROOT = Path(__file__).resolve().parents[1]


def main() -> None:
    catalog = load_catalog()
    expected_files = {f"{role['name']}.toml" for role in catalog}
    actual_files = {path.name for path in (ROOT / ".codex/agents").glob("*.toml")}
    if expected_files != actual_files:
        raise ValueError("Native profiles must exactly match the 19 registered roles")
    names = set()
    for role in catalog:
        name = role["name"]
        if name in names:
            raise ValueError(f"Duplicate agent: {name}")
        names.add(name)
        profile = tomllib.loads((ROOT / ".codex/agents" / f"{name}.toml").read_text("utf-8"))
        expected = {
            "name": name,
            "description": role["responsibility"],
            "model": role["model"],
            "model_reasoning_effort": role["effort"],
        }
        for key, value in expected.items():
            if profile.get(key) != value:
                raise ValueError(f"{name}: mismatched {key}")
        if not profile.get("developer_instructions"):
            raise ValueError(f"{name}: no developer_instructions")
        skill_path = ROOT / "skills" / role["skill"] / "SKILL.md"
        skill = skill_path.read_text(encoding="utf-8")
        if not skill.startswith(f"---\nname: {role['skill']}\ndescription: "):
            raise ValueError(f"Invalid skill metadata: {skill_path}")
        if role["dependency"] not in {entry["name"] for entry in catalog}:
            raise ValueError(f"{name}: unknown dependency")
    config = tomllib.loads((ROOT / ".codex/config.toml").read_text("utf-8"))
    if config.get("agents", {}).get("max_concurrent_threads_per_session") != 4:
        raise ValueError("Expected concurrency ceiling of four")
    if config.get("agents", {}).get("max_depth") != 1:
        raise ValueError("Expected delegation depth of one")
    print(
        f"Validated {len(names)} profiles and {len({r['skill'] for r in catalog})} skill references"
    )
    print("This validates files, not runtime profile discovery or effective model selection.")


if __name__ == "__main__":
    main()
