# QUANT CORE — handoff

Atualizado em 2026-11-30 (America/Sao_Paulo).

- **Estado** Fase 0 preservada. Fase 1.1 concluída com integração pública Binance
  Spot REST e persistência SQLite. Demais incrementos da Fase 1 seguem planejados.
- **Entrega** `src/quantcore/market_data` contém cliente assíncrono, CLI, backfill
  e SQLite. Configuração centralizada, logs JSON, testes isolados e smoke
  em `scripts/smoke_binance.py`. Contrato OHLCV v1, harness e planejamento
  multidimensional preservados. [Status](docs/PROJECT_STATUS.md)
- **Decisões** Paginação por janelas com commits transacionais por página.
  O replay usa a chave do domínio. Finais idênticos preservam a coleta original
  e conflitos entre finais interrompem a página. O corte usa o menor horário
  entre a Binance e o relógio local. [Contratos](docs/DATA_CONTRACTS.md)
- **Validação** `.\.venv\Scripts\python.exe scripts/check.py` passou no Python
  3.14.4 com **120 testes**, Ruff, mypy, pip check, 19 perfis e oito referências
  de skills. Smoke da API retornou health e OpenAPI HTTP 200. Smoke Binance
  coletou 1.381 símbolos, gravou cinco candles finais em três páginas e manteve
  cinco registros na reexecução. O comando de backfill foi validado com dados reais.
- **Limitações** Finalidade REST inferida por horário, peso local por cliente,
  SQLite com versão corrente da observação e intervalos fixos. O
  autocarregamento individual dos perfis segue sem confirmação observável.
- **Próxima tarefa** Aguardar autorização para Fase 1.2, streaming e recuperação
  contínua. [Backlog](docs/BACKLOG.md)
