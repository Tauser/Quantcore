"""Check local TOML definitions and referenced skills without using account secrets."""

import tomllib
from pathlib import Path

from agent_catalog import load_catalog
from configure_agents import agent_profile, coordinator_config

ROOT = Path(__file__).resolve().parents[1]


def main() -> None:
    catalog = load_catalog()
    expected_files = {f"{role['name']}.toml" for role in catalog}
    actual_files = {path.name for path in (ROOT / ".codex/agents").glob("*.toml")}
    if expected_files != actual_files:
        raise ValueError("Native profiles must exactly match the registered roles")
    for role in catalog:
        name = role["name"]
        profile = tomllib.loads((ROOT / ".codex/agents" / f"{name}.toml").read_text("utf-8"))
        expected = agent_profile(role)
        if set(profile) != set(expected):
            raise ValueError(f"{name}: unexpected or missing profile fields")
        for key, value in expected.items():
            if profile.get(key) != value:
                raise ValueError(f"{name}: mismatched {key}")
        skill_path = ROOT / "skills" / role["skill"] / "SKILL.md"
        skill = skill_path.read_text(encoding="utf-8")
        if not skill.startswith(f"---\nname: {role['skill']}\ndescription: "):
            raise ValueError(f"Invalid skill metadata: {skill_path}")
    config = tomllib.loads((ROOT / ".codex/config.toml").read_text("utf-8"))
    if config != coordinator_config():
        raise ValueError("Project config differs from the current harness policy; regenerate it")
    skill_count = len({role["skill"] for role in catalog})
    print(f"Validated {len(catalog)} profiles and {skill_count} skill references")
    print("This validates files, not runtime profile discovery or effective model selection.")


if __name__ == "__main__":
    main()
