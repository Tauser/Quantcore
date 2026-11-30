# Registro de agentes

Atualizado em 2026-11-30. Harness otimizado após auditoria externa da Fase 0
(aprovada com ressalvas, conforme informado pelo usuário). Fundação preservada.

## Política atual

- Coordenador e implementação: **gpt-6.2-sol / medium**.
- Exploração, documentação e tarefas simples: **gpt-6-luna / low**.
- Decisões complexas e pesquisa/validação quantitativa: **gpt-6.2-astra / high**.
- **Astra/xhigh somente para auditorias críticas com justificativa registrada**.
  O perfil independent_reviewer é reservado a esse caso; revisão rotineira usa Sol.
- No máximo dois subagentes simultâneos, max_depth=1; execução direta por padrão.

## Perfis preservados

Responsabilidades, skills e dependências: `agents/catalog.json`. As dependências
indicam handoffs possíveis, não obrigação de convocar outros agentes.

| Perfil | Modelo | Esforço |
|---|---|---|
| project_manager | gpt-6.2-sol | medium |
| software_architect | gpt-6.2-astra | high |
| quantitative_researcher | gpt-6.2-astra | high |
| financial_market_specialist | gpt-6.2-sol | medium |
| market_microstructure_specialist | gpt-6.2-astra | high |
| data_engineer | gpt-6.2-sol | medium |
| strategy_engineer | gpt-6.2-sol | medium |
| risk_management_engineer | gpt-6.2-astra | high |
| machine_learning_engineer | gpt-6.2-sol | medium |
| backtesting_specialist | gpt-6.2-sol | medium |
| backend_engineer | gpt-6.2-sol | medium |
| database_engineer | gpt-6.2-sol | medium |
| performance_engineer | gpt-6.2-sol | medium |
| devops_engineer | gpt-6.2-sol | medium |
| security_engineer | gpt-6.2-sol | medium |
| qa_engineer | gpt-6.2-sol | medium |
| independent_reviewer | gpt-6.2-astra | xhigh |
| documentation_specialist | gpt-6-luna | low |
| codebase_explorer | gpt-6-luna | low |

## Geração e integridade

`scripts/agent_catalog.py` centraliza os padrões; `scripts/configure_agents.py`
gera config e perfis. `scripts/validate_project.py` compara os arquivos com essa
política, incluindo instruções, e verifica skills, nomes únicos/seguros e dependências.
O catálogo continua com 19 funções; a integridade não depende de uma contagem fixa.
Regenerar não restaura Astra/xhigh no coordenador nem quatro slots.

AGENTS.md concentra as regras comuns. O coordenador fornece somente contexto relevante;
skills e documentos são carregados sob demanda. Revisores e exploradores não editam.
Permissões reais continuam definidas pela sessão, não pelos perfis.

## Validação e ativação

Disponibilidade anunciada dos IDs/esforços foi conferida no catálogo local do Codex.
O resultado da consulta nativa e do gate desta entrega está em SESSION_HANDOFF.md.
Nenhum subagente foi convocado nesta otimização. Histórico da Fase 0 permanece em
`docs/VALIDATION.md` e `docs/reviews/phase0.md`; modelos históricos não são padrões atuais.

Abra nova sessão do projeto para carregar os novos padrões. A configuração em disco
não troca retroativamente o modelo desta conversa. A interface atual não expõe seletor
de perfil TOML nem confirmação independente do modelo servido. Leitura da configuração
não comprova autocarregamento individual dos perfis.

Formato de referência: [Codex subagents](https://learn.chatgpt.com/docs/agent-configuration/subagents).

## Especialidades planejadas para inteligência de mercado

| Frente | Perfis existentes e atribuições |
| --- | --- |
| Microestrutura, liquidez e anomalias (MI-01, MI-02, MI-04) | `market_microstructure_specialist` define sinais verificáveis e integridade do book. `financial_market_specialist` verifica convenções e interpretações de fluxos. |
| Derivativos, macro e sessões (MI-03, MI-05, MI-08) | `financial_market_specialist` responde por instrumentos, séries, benchmarks e calendários. `data_engineer` valida cobertura, granularidade e disponibilidade. |
| Bitcoin e notícias (MI-06, MI-07) | `data_engineer` lidera coleta, revisões, reorgs e procedência. `security_engineer` verifica limites de confiança e tratamento de conteúdo externo. `documentation_specialist` registra cobertura, licenças e limitações. |
| Fusão (MI-09) | `software_architect` define as fronteiras. `quantitative_researcher` valida dependência entre famílias de evidências. `risk_management_engineer` define abstenção e gates. `strategy_engineer` integra as evidências às decisões simuladas. |
| Event Study (MI-10) | `quantitative_researcher` define hipóteses e inferência. `backtesting_specialist` verifica replay causal e benchmarks. `machine_learning_engineer` verifica divisão temporal e calibração quando aplicável. |
| Contratos, entrega e operação | `backend_engineer` compõe contratos e API. `database_engineer` preserva revisões e idempotência. `performance_engineer` mede latência e capacidade. `devops_engineer` instrumenta execução e recuperação. |
| Coordenação e verificação | `project_manager` ordena dependências e gates. `qa_engineer` testa invariantes e falhas. `codebase_explorer` identifica contratos e caminhos existentes em somente leitura. `independent_reviewer` audita pontos críticos quando houver justificativa registrada. |

Esta distribuição orienta futuras tarefas dos 19 perfis do catálogo. Skills
especializadas serão acrescentadas conforme uma implementação demonstrar necessidade.
