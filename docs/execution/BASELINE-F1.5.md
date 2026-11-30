# QUANT CORE — handoff

Atualizado em 2026-11-30 (America/Sao_Paulo).

- **Git** A Fase 1.4 auditada em `aa36d77750fef84ae7b682834157fc491a7fc1cf`
  foi integrada por fast-forward à `main`. A Fase 1.5 está na branch
  `codex/market-microstructure`.
- **Entrega** Trades individuais e agregados Spot e USD‑M, book local por
  protocolo, OHLCV ampliado, auditoria de candles, evidência pós-commit,
  polling e recuperação de finais USD‑M. O SQLite conserva `user_version=3`.
  [Contratos](../DATA_CONTRACTS.md#microestrutura-binance-v1) ·
  [Operação](../../README.md#coletar-e-consultar-microestrutura-binance)
- **Gate** `scripts/check.py` passou no venv com 196 testes, Ruff, mypy,
  pip check, 19 perfis e oito referências de skills. As três rodadas
  sintéticas de 12.000 trades mediram entre 755,51 e 793,83 eventos/s.
- **Rede** BTCUSDT e ETHUSDT sincronizaram nos quatro books. Trades
  individuais e agregados foram persistidos em ambos os mercados. O smoke
  de derivativos gravou dois checkpoints e 40 observações REST recebidas,
  com seis duplicações. Os três SQLite retornaram `integrity_check = ok`.
  [Resultados](../PROJECT_STATUS.md#fase-15--microestrutura-e-fundação-de-dados)
- **Pendências** Auditar os 68 candles no SQLite original da Fase 1.3
  quando disponível, testar WAL com runtime corrigido e prolongar
  medições de memória, filas e crescimento. Trades individuais USD‑M
  têm cobertura REST recente e os gaps observados ficaram registrados.
  A Fase 2 aguarda autorização.
