# QUANT CORE — handoff

Atualizado em 2026-11-30 (America/Sao_Paulo).

- **Git** A Fase 1.2 auditada em `299f325` foi integrada por fast-forward à
  `main` local. A revisão automática bloqueou o push direto da `main`.
  A Fase 1.3 usa a branch `codex/market-data-reliability`.
- **Entrega** O coletor supervisiona relógio, filas e saúde por série. O
  SQLite v3 amplia consultas de finais e conflitos e mantém os contratos
  OHLCV v1/v2. [Contratos](docs/DATA_CONTRACTS.md#status-operacional-da-coleta-spot)
- **Gate** `.\.venv\Scripts\python.exe scripts/check.py` passou com 158 testes,
  Ruff, mypy, pip check, 19 perfis e oito referências de skills.
- **Evidências** O benchmark sintético de 10, 25, 50 e 100 séries gravou
  todos os eventos e drenou a fila. O smoke público gravou finais REST e
  WebSocket para BTC/USDT e ETH/USDT em 1s e 1m. O smoke REST legado passou.
  O offset estimado no smoke foi +10.563,06 ms com incerteza de ±140,06 ms.
  [Status](docs/PROJECT_STATUS.md#fase-13--market-data-reliability)
- **Limites** A máquina reportou relógio não sincronizado. O SQLite 3.50.4
  opera em DELETE/EXTRA. A operação prolongada e o modo WAL em runtime
  corrigido aguardam execução local. [Comandos](README.md#verificar-estabilidade-e-recuperação)
- **Próxima tarefa** Validar operação prolongada e WAL corrigido conforme
  autorização. A Fase 1.4 aguarda autorização. [Backlog](docs/BACKLOG.md)
