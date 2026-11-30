# Status do projeto

Atualizado em 2026-11-30 (America/Sao_Paulo).

Pós-Fase 0: auditoria externa aprovada com ressalvas, conforme informado pelo usuário.
Harness otimizado pelo coordenador, sem subagentes: Sol/medium, dois filhos simultâneos
no máximo e profundidade um. Os 19 perfis foram preservados. Estado compacto e
validação da entrega mais recente: [SESSION_HANDOFF.md](../SESSION_HANDOFF.md).

Fase 0 implementada e validada localmente com as limitações operacionais abaixo.
Fases 1–9 planejadas. Não há conexão de mercado ou execução financeira.

## Entregas

- Python 3.14.4 em ambiente virtual local, dependências exatas registradas no lock.
- Pacote src/quantcore, contratos OHLCV imutáveis, UTC e Decimal exato.
- Configuração via ambiente, logs JSON, API liveness/OpenAPI sem GUI.
- Requisitos, arquitetura, ADR, backlog e documentação por motor.
- 19 perfis de agentes, oito skills locais e colaboração nativa real.
- Scripts de instalação, qualidade e smoke HTTP em loopback.

## Validação concluída

Gate integrado: 80 testes aprovados; Ruff lint/formatação, mypy e pip check sem erros.
Smoke HTTP real: health 200 e OpenAPI 200, servidor encerrado ao terminar.
Revisão independente Astra: 80 testes aprovados em execução separada, sem bloqueadores
restantes após correções. As oito skills passaram no validador skill-creator.
Veja [evidências](VALIDATION.md) e [revisão](reviews/phase0.md).

## Limites e próximas tarefas

Não há dados reais persistidos, indicadores, sinais, backtesting, paper trading,
notícias ou ML. Nenhuma funcionalidade futura foi simulada como disponível.
Linux e ARM64 ainda não testados. A API local não possui autenticação.

A configuração geral foi confirmada pelo app-server. O autocarregamento individual
dos TOML na sessão atual não é observável pela ferramenta de colaboração; os agentes
foram executados explicitamente com modelos e instruções solicitados. Uma nova sessão
deve confirmar reconhecimento dos perfis. Não houve substituição silenciosa de modelo.

Próxima fase: integração pública Binance, backfill e streaming OHLCV com persistência
SQLite, qualidade e recuperação, seguindo docs/BACKLOG.md. O início da Fase 1 depende de autorização.

## Expansão do planejamento de inteligência de mercado

- Os dez motores planejados estão rastreados pelos requisitos MI-01 a MI-10,
  pelos critérios de aceite do backlog e pela sequência do roadmap. A primeira
  fusão está planejada para F3, os primeiros estudos para F5 e a expansão de
  contexto macro, on-chain e notícias para F8.
- Atualizados MASTER_PLAN, ARCHITECTURE, REQUIREMENTS, DATA_CONTRACTS, ROADMAP,
  BACKLOG e AGENT_REGISTRY. Criados o [registro de fontes](DATA_SOURCE_REGISTRY.md),
  as [hipóteses de pesquisa](RESEARCH_HYPOTHESES.md), a [especificação de fusão](MARKET_FUSION.md)
  e o [ADR 0002](adr/0002-market-intelligence.md).
- Validação desta entrega com `.\.venv\Scripts\python.exe scripts/check.py` no
  Python 3.14.4. Passaram os 80 testes, Ruff lint e formatação, mypy, pip check e
  o validador de 19 perfis e oito referências de skills.
- A triagem de fontes foi documental. Custos, licenças, latência e cobertura
  histórica ainda precisam de verificação por dataset e endpoint. Motores e
  contratos futuros permanecem no planejamento. Código e harness preservados.
