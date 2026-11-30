# QUANT CORE — regras de trabalho

## Escopo e arquitetura
Backend headless, API-first, monólito modular Python. Não desenvolver GUI, execução
financeira real ou integração física nesta etapa. Dados sintéticos apenas em testes
explicitamente identificados. Não inventar resultados ou probabilidades de sucesso.
Comece por [SESSION_HANDOFF.md](SESSION_HANDOFF.md). Confira
[o estado operacional](docs/execution/STATE.md) e o Git antes de retomar. Consulte
[o índice](docs/roadmap/INCREMENTOS.md) e leia somente o prompt do incremento e os
contratos, decisões e skills necessários. [Retomada](docs/execution/RETOMAR.md)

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
O Product Owner autorizou as fases 2 a 9 em sequência, conforme o
[ADR 0007](docs/adr/0007-governanca-e-execucao.md). O gerente verifica dependências,
implementa, revisa, valida e avança quando os gates forem satisfeitos. Mudança
fundamental de escopo, custo, credencial ou permissão adicional exige intervenção.
Registre comandos, resultados, limites e próxima ação no estado operacional e
nas auditorias pertinentes. [Governança](docs/governance/README.md)
Ao concluir e validar uma entrega, registre as alterações entregues em commits
locais pequenos e faça push da branch para o remoto `origin` do QuantCore. O
usuário autorizou esse fluxo como padrão. Preserve modificações alheias e o
histórico remoto. Outras publicações e mensagens externas exigem pedido.
Não mude configuração global do Codex. Regras de agentes não ampliam sandbox
ou permissões reais.
