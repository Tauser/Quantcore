"""Generate project-local native agent files from the reviewed registry."""

import json
from pathlib import Path

from agent_catalog import load_catalog

ROOT = Path(__file__).resolve().parents[1]


def main() -> None:
    roles = load_catalog()
    target = ROOT / ".codex"
    (target / "agents").mkdir(parents=True, exist_ok=True)
    (target / "config.toml").write_text(
        "# Project-local defaults; never change global configuration.\n"
        'model = "gpt-6.2-astra"\n'
        'model_reasoning_effort = "xhigh"\n'
        'developer_instructions = "Atue como Project Manager do QuantCore. '
        "Siga AGENTS.md e docs/AGENT_REGISTRY.md. Coordene gates e evidências. "
        'Delegação somente pelo coordenador, sem recursão."\n\n'
        "[agents]\n"
        "enabled = true\n"
        "max_concurrent_threads_per_session = 4\n"
        "max_depth = 1\n",
        encoding="utf-8",
    )
    for role in roles:
        instruction = (
            f"Responsabilidade: {role['responsibility']}\n"
            "Leia AGENTS.md e docs/AGENT_REGISTRY.md. "
            f"Skill: skills/{role['skill']}/SKILL.md. "
            f"Dependência principal: {role['dependency']}.\n"
            "Limite: apenas escopo e arquivos atribuídos pelo coordenador; "
            "não delegue a outros agentes. Ferramentas autorizadas: leitura, shell, "
            "patch e documentação oficial conforme tarefa e permissões reais da sessão. "
            "Revisores e exploradores não editam arquivos. Não enviar mensagens externas, "
            "não operar dinheiro real e não mudar configuração global.\n"
            "Aceite: contratos explícitos, testes relevantes executados e resultados reais; "
            "não invente integrações nem métricas. Revisão: encaminhe ao coordenador "
            "arquivos, comandos, resultados, limitações e modelo efetivo se observável. "
            "Implementação crítica exige revisão independente."
        )
        values = {
            "name": role["name"],
            "description": role["responsibility"],
            "model": role["model"],
            "model_reasoning_effort": role["effort"],
            "developer_instructions": instruction,
        }
        content = "\n".join(
            f"{key} = {json.dumps(value, ensure_ascii=False)}" for key, value in values.items()
        )
        (target / "agents" / f"{role['name']}.toml").write_text(content + "\n", encoding="utf-8")
    print(f"Wrote project config and {len(roles)} agent definitions")


if __name__ == "__main__":
    main()
