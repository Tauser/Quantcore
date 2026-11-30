# QUANT CORE — regras de trabalho

## Escopo e arquitetura
Backend headless, API-first, monólito modular Python. Não desenvolver GUI, execução
financeira real ou integração física nesta etapa. Dados sintéticos apenas em testes
explicitamente identificados. Não inventar resultados ou probabilidades de sucesso.
O prompt de origem está em `docs/INITIAL_PROMPT.md`; requisitos futuros não significam
funcionalidades implementadas. Consulte `docs/PROJECT_STATUS.md` e `docs/BACKLOG.md`.

Código em `src/quantcore`, testes em `tests`. Domínio/contratos não importam a API,
adaptadores ou clientes de rede. A API compõe dependências por factory. Não adicionar
serviços externos, filas ou abstrações sem requisito e ADR. Timestamps conscientes
de fuso normalizados em UTC; valores financeiros como Decimal exato, serializado
como texto. Rejeitar floats, booleanos e valores não finitos nesses campos.

## Desenvolvimento e validação
Python 3.14. Use `.venv/Scripts/python.exe` no Windows ou `.venv/bin/python` em Unix.
Instalação e comandos estão no README. Execute `python scripts/check.py` no venv:
Ruff check, Ruff format --check, mypy, pytest e pip check. Não declarar teste aprovado
sem execução. Rede não participa da suíte padrão. Cada contrato crítico precisa de
testes de invariantes e fronteiras. Não criar exemplos sintéticos como dados reais.
Não registrar segredos, bodies externos ou configurações completas em logs.

## Agentes e skills
O usuário solicitou agentes reais especializados. O coordenador pode delegar tarefas
com escopo e dono de arquivos explícitos; implementação e revisão devem ser separadas.
Limite de quatro agentes concorrentes, respeitando o teto real da sessão (inclui o
coordenador quando imposto). Subagentes não delegam. Não criar chats de usuário para
subtarefas. Perfis locais: `.codex/agents`; catálogo: `agents/catalog.json` e
`docs/AGENT_REGISTRY.md`. Não alegar carregamento de perfil apenas pelo nome da tarefa.
Registre modelo solicitado, resultado e modelo efetivo somente se observável.

Skills versionadas estão em `skills/quantcore-*/SKILL.md`; leia a pertinente antes
do trabalho. `quantcore-documentation`: requisitos, ADRs e evidências;
`quantcore-exchange-data`: ingestão, persistência e microestrutura;
`quantcore-quant-validation`: indicadores, estratégia, estatística e ML;
`quantcore-backtesting`: simulação e validação temporal; `quantcore-risk`: risco;
`quantcore-api`: contratos HTTP; `quantcore-quality`: testes, desempenho e operação;
`quantcore-security-review`: revisão independente e segurança.

## Entrega
Atualize o status com arquivos, comandos, resultados, limitações e próximas tarefas.
Use commits locais pequenos quando autorizados; nunca publique ou envie mensagens
externas sem pedido. Preserve modificações alheias. Não mude configuração global
do Codex. Regras de agentes não ampliam sandbox ou permissões reais.
