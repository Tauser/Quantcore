# F5.3 — Performance Engine (checkpoint, revisão e smoke)

Prompt: [05.3-performance.md](../roadmap/prompts/05.3-performance.md). Referência: [PERFORMANCE.md](../PERFORMANCE.md).
Estado: implementado e revisado; gate completo e publicação pendentes de aprovação.

## Testes
`tests/test_performance.py`: 35 testes (exemplos manuais, séries constantes, zero trades, todas
ganhas/perdidas, drawdowns, custos, decomposição, propriedade Hypothesis, bootstrap, benchmarks,
manifesto/reprodução, alinhamento de custo do risco).

## Revisão independente (subagente, sem revisor humano, 2026-12-08)
Nenhum bloqueante. Quatro não bloqueantes corrigidos com teste: digest sem `liquidity`/`bar_open_at`
e ordenado por id; ids órfãos em regimes/orçamentos; `largest_loss` zero sem perdas (agora indefinido);
percentil superior assimétrico. Limitação registrada: liquidações de margem não são `Fill`.
Achado próprio: ordenar fills por `fill_id` embaralhava fills no mesmo instante (gerava trade short falso); agora a ordem do ledger é mantida.

## Smoke
`scripts/smoke_performance.py` sobre o dataset reconstruído da F5.1 (336 cortes, caixa 10.000), saída em
`.artifacts/phase5.3/smoke-performance.json`. Todas as execuções reproduzem o hash.

| Execução | Trades | Retorno líquido | Acima do orçamento |
| --- | --- | --- | --- |
| market, política padrão | 10 | −0,55% | 2 (até 1,16×) |
| market, política alinhada | 0 | 0 | — |
| limit, política alinhada | 0 | 0 | — |
| diagnóstico (R/R 0,5, não candidato) | 60 | −2,14% | 4 (até 1,15×) |

- O orçamento do 05.2 foi confirmado de forma independente. Buy-and-hold do universo: −18,8%.
- Alinhar as taxas rejeita todos os sinais: os 10 trades antigos só passavam por custo subestimado.
- Mesmo alinhado, 4 de 60 passam do orçamento: o risco dimensiona pelo fechamento e o market preenche na abertura seguinte (até ~1% acima). Pendência de contrato risco/execução.
- Amostras pequenas: intervalos de expectancy e hit rate indefinidos no run de 10 trades.

## Pendências
Gate completo (`scripts/check.py`), decisão sobre o desvio de entrada, margem/liquidação e funding no benchmark, STATE/HANDOFF.
