# QUANT CORE — handoff

Atualizado em 2026-11-30 (America/Sao_Paulo).

- **Estado** Fases 0, 1.1 e 1.2 validadas. O coletor público de klines Binance
  Spot usa WebSocket, REST e SQLite. [Status](docs/PROJECT_STATUS.md)
- **Entrega** `src/quantcore/market_data` contém o comando `stream`,
  a reconexão, a recuperação paginada, as métricas e a migração SQLite v2.
  A assinatura precede o backfill e a recuperação mantém lacunas duráveis.
  O contrato distingue relógio da exchange, chegada local e disponibilidade.
  [Contratos](docs/DATA_CONTRACTS.md) · [Como executar](README.md#coleta-contínua)
- **Validação** `.\.venv\Scripts\python.exe scripts/check.py` retornou 0
  no Python 3.14.4, com **149 testes**, Ruff, mypy, pip check, 19 perfis
  e oito referências de skills. O smoke `scripts/smoke_binance_stream.py`
  gravou dois finais REST e um WebSocket de BTC/USDT 1m em chaves únicas.
  O smoke legado `scripts/smoke_binance.py` gravou cinco candles e os
  preservou no replay. Ambos foram executados com o Python do venv.
- **Limites** Reconexão e reparo de gaps foram validados sem rede.
  A recuperação REST usa finalidade inferida após carência de 30 s por
  padrão. Preserva finais e não recupera o histórico de parciais.
  A cota local cobre o processo e a Binance aplica a cota por IP.
  A descoberta de perfis em runtime segue sem confirmação observável.
- **Próxima tarefa** Aguardar autorização para o próximo incremento.
  [Backlog](docs/BACKLOG.md)
