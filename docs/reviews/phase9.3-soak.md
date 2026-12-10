# Soak de 1 h em memória (09.3)

Executado em 2026-12-10 01:19 UTC com `scripts/soak_memory.py --minutes 60`: candles públicos da
Binance Spot (1m, BTC, ETH, SOL, BNB, XRP), pipeline real (estratégias, risco, execução simulada) com o
journal paper em memória. Nenhum dado de mercado escrito (medido: nenhum arquivo novo em `data/`) nem
em log. Guardado só o resumo.

| Medida | Resultado |
| --- | --- |
| Duração | 60,9 min |
| Candles aplicados | 301 (esperado ~300) |
| Reconexões | 1 (`ConnectionClosedError`), recuperada, sem bar não observado |
| Frames inválidos / séries bloqueadas / erros | 0 / 0 / 0 |
| Reconciliação | ok |
| Atraso de recebimento | p50 0,29 s, p95 0,61 s |
| Ingestão por candle | p50 6,7 ms, p95 9,2 ms, máx 10,9 ms |
| Memória (RSS) | 43–82 MB, sem tendência de alta |
| CPU | 5,3 s no total |

Soak de 24 h: opcional, não executado.
