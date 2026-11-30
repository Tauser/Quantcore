# Status do projeto

Atualizado em 2026-11-29 (America/Sao_Paulo).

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
SQLite, qualidade e recuperação, seguindo docs/BACKLOG.md. O escopo autorizado nesta
entrega é Fase 0.
