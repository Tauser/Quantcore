# Registro de agentes

Data: 2026-11-29. Fonte: `agents/catalog.json`; geração: `scripts/configure_agents.py`.
Cada função possui TOML em `.codex/agents/`. O config local solicita PM Astra/xhigh,
sem alterar retroativamente o modelo desta conversa.

| Função / nome | Modelo solicitado | Esforço | Responsabilidade | Skill | Dependência |
|---|---|---|---|---|---|
| Project Manager (`project_manager`) | gpt-6.2-astra | xhigh | Decompor tarefas, coordenar donos de arquivos e validar gates de fase. | quantcore-documentation | independent_reviewer |
| Software Architect (`software_architect`) | gpt-6.2-astra | xhigh | Definir fronteiras de módulos, contratos e ADRs com alternativas. | quantcore-documentation | project_manager |
| Quantitative Researcher (`quantitative_researcher`) | gpt-6.2-astra | xhigh | Definir hipóteses, fórmulas, referências e critérios de validação matemática. | quantcore-quant-validation | data_engineer |
| Financial Market Specialist (`financial_market_specialist`) | gpt-6.2-astra | high | Verificar convenções de mercados, instrumentos e custos sem recomendar operações reais. | quantcore-exchange-data | quantitative_researcher |
| Market Microstructure Specialist (`market_microstructure_specialist`) | gpt-6.2-astra | high | Definir sequenciamento de book, spread, liquidez e limitações da execução simulada. | quantcore-exchange-data | data_engineer |
| Data Engineer (`data_engineer`) | gpt-6.2-sol | high | Implementar ingestão, qualidade, procedência, idempotência e recuperação. | quantcore-exchange-data | software_architect |
| Strategy Engineer (`strategy_engineer`) | gpt-6.2-astra | high | Implementar estratégias versionadas com evidências e ausência explícita de sinal. | quantcore-quant-validation | quantitative_researcher |
| Risk Management Engineer (`risk_management_engineer`) | gpt-6.2-astra | xhigh | Definir limites, exposição e bloqueio por dados inválidos ou desatualizados. | quantcore-risk | strategy_engineer |
| Machine Learning Engineer (`machine_learning_engineer`) | gpt-6.2-astra | high | Definir pipelines temporais sem leakage e aprovação fora da amostra. | quantcore-quant-validation | data_engineer |
| Backtesting Specialist (`backtesting_specialist`) | gpt-6.2-astra | xhigh | Implementar simulação causal com custos e regras determinísticas de execução. | quantcore-backtesting | strategy_engineer |
| Backend Engineer (`backend_engineer`) | gpt-6.2-sol | high | Implementar composição, API e tratamento de erros com contratos tipados. | quantcore-api | software_architect |
| Database Engineer (`database_engineer`) | gpt-6.2-sol | high | Definir persistência, migrações, transações e chaves de deduplicação. | quantcore-exchange-data | data_engineer |
| Performance Engineer (`performance_engineer`) | gpt-6.2-sol | high | Medir gargalos reais antes de otimizar, registrando hardware e distribuição de latência. | quantcore-quality | backend_engineer |
| DevOps Engineer (`devops_engineer`) | gpt-6.2-sol | medium | Manter instalação reproduzível, scripts e observabilidade local. | quantcore-quality | backend_engineer |
| Security Engineer (`security_engineer`) | gpt-6.2-astra | high | Revisar fronteiras de confiança, segredos, dependências e exposição de API. | quantcore-security-review | backend_engineer |
| QA Engineer (`qa_engineer`) | gpt-6.2-sol | high | Validar invariantes e falhas com testes isolados, propriedades e evidências reais. | quantcore-quality | backend_engineer |
| Independent Technical Reviewer (`independent_reviewer`) | gpt-6.2-astra | xhigh | Revisar código e evidências independentemente; reportar defeitos reproduzíveis sem editar. | quantcore-security-review | qa_engineer |
| Documentation Specialist (`documentation_specialist`) | gpt-6.2-sol | medium | Manter requisitos, backlog, decisões e status coerentes com execução observada. | quantcore-documentation | project_manager |
| Codebase Explorer (`codebase_explorer`) | gpt-6-luna | high | Explorar arquivos e dependências em somente leitura com referências exatas. | quantcore-documentation | project_manager |

## Regras comuns

O coordenador atribui escopo e propriedade de arquivos; filhos não delegam.
Ferramentas: shell, leitura, patch, documentação oficial e colaboração nativa dentro
das permissões reais da sessão. Revisores/exploradores não editam. Configuração não
amplia sandbox, não autoriza mensagens externas, publicação ou operações financeiras.
Máximo configurado: quatro agentes. Nesta sessão são quatro slots incluindo o
coordenador, portanto no máximo três filhos ativos.

Aceite: arquivos, comandos, saídas reais, limitações e revisão independente de código
crítico. Dependências na tabela indicam handoff, não ativação simultânea. Implementação
e revisão pertencem a agentes distintos. O coordenador integra correções e valida.

## Skills e descoberta

Oito skills consolidam as 17 áreas: documentation (pesquisa oficial/documentação),
exchange-data (exchanges/dados/persistência), quant-validation (matemática/pesquisa/
estratégia/estatística/ML), backtesting (simulação/validação temporal), risk, api,
quality (testes/performance/observabilidade), security-review (revisão/segurança).
Leia os caminhos `skills/quantcore-*/SKILL.md` citados em AGENTS.md. Não houve
instalação global; os subagentes recebem referências explícitas às skills locais.

## Evidência de execução

Os IDs e esforços pedidos estão no catálogo local de modelos e na interface nativa.
Disponibilidade anunciada não comprova o modelo servido em uma chamada.

| Tarefa real | Solicitação | Resultado |
|---|---|---|
| architecture_review | gpt-6.2-astra / xhigh | Parecer recebido, arquitetura aprovada |
| backend_foundation | gpt-6.2-sol / high | Implementação e correções de src e tests |
| documentation_foundation | gpt-6.2-sol / medium | 14 documentos entregues |
| independent_review | gpt-6.2-astra / xhigh | Revisão de contratos, API, scripts e evidências |

A consulta nativa `config/read`, com cwd deste projeto, retornou a camada .codex
habilitada, modelo gpt-6.2-astra, esforço xhigh, teto de quatro agentes e max_depth=1.
O limite de profundidade é entendido pelo cliente instalado e proíbe filhos de filhos.
O app-server também passou na leitura de configuração em modo estrito.

A ferramenta aceita modelo/esforço explícitos, mas não possui seletor de perfil TOML.
Os filhos receberam instruções e referências explicitamente; nome de tarefa não prova
carregamento automático de perfil. Não há telemetria independente do modelo efetivo.
A validação dos arquivos não comprova autoload na sessão atual. Para carregar as novas
configurações, inicie nova sessão do projeto e confirme os perfis; reiniciar não garante
corrigir limitações da interface. Isso não impediu o uso de subagentes nativos reais.

## Fontes oficiais consultadas

- [Subagentes e formato TOML](https://learn.chatgpt.com/docs/agent-configuration/subagents), 2026-11-29.
- [Configuração](https://learn.chatgpt.com/docs/config-file/config-reference), 2026-11-29.
