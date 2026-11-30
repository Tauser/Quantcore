# QUANT CORE — regras de trabalho

## Escopo e arquitetura
Backend headless, API-first, monólito modular Python. Não desenvolver GUI, execução
financeira real ou integração física nesta etapa. Dados sintéticos apenas em testes
explicitamente identificados. Não inventar resultados ou probabilidades de sucesso.
Comece por `SESSION_HANDOFF.md`. Abra requisitos, status ou backlog apenas quando
relevantes à tarefa; requisitos futuros não significam funcionalidades implementadas.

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
Coordenador e implementação: Sol/medium. Execute diretamente por padrão; delegue
somente com necessidade concreta, escopo e dono de arquivos definidos. Limite de dois
subagentes simultâneos, respeitando limites menores do runtime; max_depth=1 e filhos
não delegam. Não criar chats de usuário para subtarefas.

Luna/low: exploração, documentação e tarefas simples. Astra/high: decisões complexas,
pesquisa quantitativa e validação matemática. Astra/xhigh: exclusivamente auditoria
crítica com justificativa registrada; revisão rotineira usa Sol/medium. Separe revisão
de implementação quando a criticidade justificar. Perfis ficam em `.codex/agents`;
responsabilidades, skills e dependências em `agents/catalog.json`. Não alegue modelo
efetivo ou autocarregamento de perfil sem evidência; não substitua modelo silenciosamente.

## Contexto e eficiência
Não carregue toda a documentação. Leia skills em `skills/` apenas quando pertinentes.
Envie aos filhos só objetivo, restrições, arquivos e critérios necessários, sem herdar
todo o histórico. Evite instruções duplicadas e releitura de arquivos inalterados.
Prefira scripts/checks determinísticos a análises repetidas por LLM. Respostas e
handoffs devem ser compactos. Atualize `SESSION_HANDOFF.md` ao encerrar uma entrega.

## Entrega
Atualize o status com arquivos, comandos, resultados, limitações e próximas tarefas.
Ao concluir e validar uma entrega, registre as alterações entregues em commits
locais pequenos e faça push da branch para o remoto `origin` do QuantCore. O
usuário autorizou esse fluxo como padrão. Preserve modificações alheias e o
histórico remoto. Outras publicações e mensagens externas exigem pedido.
Não mude configuração global do Codex. Regras de agentes não ampliam sandbox
ou permissões reais.
