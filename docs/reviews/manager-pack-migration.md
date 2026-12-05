# Auditoria da migração da gerência técnica

2026-11-30 (America/Sao_Paulo). Revisão pelo executor da migração.

| Material de origem | Destino oficial |
| --- | --- |
| Bootstrap e instruções de instalação do README | [ADR 0007](../adr/0007-governanca-e-execucao.md), [gerência](../governance/GERENCIA.md) e [estado operacional](../execution/STATE.md) |
| Procedimento de retomada | [RETOMAR.md](../execution/RETOMAR.md) |
| Índice e 39 prompts | [INCREMENTOS.md](../roadmap/INCREMENTOS.md) e [prompts](../roadmap/prompts/) |
| Seis políticas, fontes e evidência legada | [Governança](../governance/) |
| Quatro modelos | [Templates](../templates/) |
| Manifesto de instalação | [SHA-256 original](manager-pack-v1.sha256.json) |

O manifesto conferiu os 53 arquivos originais. Os blocos comuns dos prompts
foram centralizados no loop do gerente e no gate de publicação. O plano
diretor, o roadmap e o backlog mudaram para a pasta de planejamento. O
handoff anterior foi preservado como [checkpoint da F1.5](../execution/BASELINE-F1.5.md).
Os históricos e contratos técnicos continuam disponíveis nos documentos do projeto.

O gate `./.venv/Scripts/python.exe scripts/check.py` passou com Python
3.14.4 no Windows. Validados Ruff lint, Ruff format, mypy, 196 testes, pip check,
19 perfis e oito referências de skills. A validação dos perfis foi estática.
Nenhum smoke de rede ou benchmark foi necessário para a migração documental.

A cópia de instalação e o log local ficam fora do commit. Os hashes do
manifesto documentam os insumos originais.

A verificação comparou o conteúdo específico e os critérios de aceite dos
39 prompts, confirmou os quatro modelos, as seis políticas, os 270 links
locais e a preservação do harness. A estrutura oficial funciona sem a pasta
de instalação. Após confirmar o commit no origin, a cópia local fica apta
para remoção.
