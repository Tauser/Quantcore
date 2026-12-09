# Checkpoint 07.1 — Paper engine

Estado: `implemented` (sem commit; aguarda aprovação). Referência: [PAPER.md](../PAPER.md).

## Entrega
`quantcore.paper` (config, store atômico com hash em cadeia, guarda fail-closed, motor, feed
público em memória), `snapshot()/restore()` no ledger e no simulador da F5.2, protocolo
`BarView` no `StrategyStep`. Decisão do PO: nenhum dado de mercado é gravado.

## Evidências
- Gate no Windows (Python 3.14.4): Ruff, mypy em 169 arquivos, 1.301 testes, pip check.
  57 testes novos: morte em 4 pontos de 5 unidades, processo morto de fato, reentrega,
  fora de ordem, lacunas, conflito de revisão, halt, breaker, reconcile, cancel/parcial,
  funding, catch-up multi-série, ausência de rede/credencial fora de `live.py`.
- Smoke real de 4 min (Binance Spot pública, 1m, BTC/ETH, estratégias do catálogo,
  `exploratory`): 9 candles aplicados, 5 sinais, todos rejeitados pelo risco, nenhuma
  posição; ledger reconcilia, restart reconstruído do journal + REST dá os mesmos
  fingerprints, journal sem preços. Ingestão p50 352 ms, p95 654 ms (domina a avaliação das
  estratégias), RSS 75 MB, journal 94 KB. Não mede desempenho de estratégia.

## Revisão independente (subagente, sem revisor humano)
Dois bloqueantes corrigidos com teste: (1) backfill após queda saía com `available_at` maior
que o do candle ao vivo e bloqueava a série; (2) série bloqueada deixava de aplicar stops e
fills. Corrigidos também: colisão de event_id após `clear_block`, ordem do `catch_up`
(por `end_at`), janela após `accept_gap`, revisão em candle bufferizado, cancel de ordem
terminal.

## Pendências
- Funding atrasado (anterior ao último lançamento) é recusado e journalado, não liquidado.
- Verificação journal x checkpoint cobre ledger e contagem de ordens; o checkpoint não grava
  o hash da ponta da cadeia (truncar o fim do journal sem ledger passa).
- Sem book real ao vivo; checkpoint completo por candle (custo cresce com o histórico).
- Nenhuma estratégia aprovada para paper; só `exploratory`.
