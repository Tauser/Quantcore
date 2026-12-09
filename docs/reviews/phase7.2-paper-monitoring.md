# Checkpoint 07.2 — Monitoramento e comparação

Estado: `implemented` (sem commit). Referência: [PAPER.md](../PAPER.md).

## Entrega
`PaperFleet` (conta isolada por estratégia), `build_report` com o Performance Engine,
alertas locais estruturados, divergência paper × replay ideal, `scripts/soak_paper.py`.

## Evidências
- Gate no Windows (Python 3.14.4): Ruff, mypy em 171 arquivos, 1.307 testes, pip check.
- Soak real de 8 min (Binance Spot pública, 1m, BTC/ETH, quatro estratégias do catálogo, uma
  conta cada, 2 restarts do fleet): 19 candles aplicados após o aquecimento; contas inalteradas
  e reconciliadas após cada restart; RSS 75–80 MB; journals 360 KB no total; ingestão p50
  447 ms, máx 755 ms (domina a avaliação das estratégias). Nenhum sinal virou ordem: todas as
  contas ficaram sem fills (`no_activity`) e sem divergência contra o replay ideal. Não mede
  desempenho de estratégia.
- Os blocos de candles bloqueados diferem entre paper (2) e replay (6) porque o gêmeo do
  replay reaquece a janela só com o histórico inicial; a divergência de ordens e fills é nula.

## Limites
Janela real de minutos, sem posição aberta: sem amostra para qualquer conclusão sobre
estratégias. Operação contínua exige autorização específica.
