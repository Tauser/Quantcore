# QUANT CORE — handoff

Atualizado em 2026-11-30 (America/Sao_Paulo).

- **Git** A Fase 1.3, auditada em `a07f9d9`, foi integrada à `main` no
  merge `3ec326a`. A implementação da Fase 1.4 está em `a033b78` na
  branch `codex/binance-usdm-futures`. [PR #1](https://github.com/Tauser/Quantcore/pull/1)
- **Entrega** Contratos v1, catálogo, REST assíncrono, WebSocket supervisionado,
  CLI e SQLite para perpétuos Binance USD‑M. O namespace aditivo mantém
  `user_version=3` e o filtro causal exige disponibilidade qualificada.
  [Contratos](docs/DATA_CONTRACTS.md#derivativos-binance-usdm-v1)
- **Gate** `.\.venv\Scripts\python.exe scripts/check.py` passou com 176 testes,
  Ruff, mypy, pip check, 19 perfis e oito referências de skills.
- **Fase 1.4 observada** Os smokes públicos com BTCUSDT e ETHUSDT gravaram
  2.598 observações REST qualificadas e 1.312 observações WebSocket, com um
  evento de liquidação observado por símbolo no smoke final. Integridade
  SQLite `ok` nas duas execuções. [Status](docs/PROJECT_STATUS.md#fase-14--derivatives-market-data)
- **Pendências da Fase 1.3** Qualificar registros anteriores à sincronização,
  validar WAL em runtime corrigido e prolongar a medição de memória. O relato
  externo de uma hora foi registrado com 68 anomalias de disponibilidade.
  [Evidência externa](docs/PROJECT_STATUS.md#auditoria-e-operação-real-de-uma-hora)
- **Operação USD‑M** O histórico REST recupera candles finais por janela. O
  feed de liquidações tem cobertura amostral. A Fase 1.5 aguarda autorização.
  [Comandos](README.md#coletar-perpétuos-binance-usdm)
