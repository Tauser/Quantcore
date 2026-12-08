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

## Desvio de entrada (resolvido em 2026-12-08)
Opção C: `RiskPolicy.entry_gap_rate` (1 %) dimensiona contra a pior entrada, e a ordem a mercado leva
`price_protection` (`sizing.max_entry_price`); o simulador cancela o fill acima dela. Gate: 1.176
testes. Smoke repetido (`.artifacts/phase5.4pre/`): com a margem, os quatro runs rejeitam os 1.393
sinais, inclusive o diagnóstico R/R 0,5, e portanto 0 trades acima do orçamento. Os pisos não foram
afrouxados. Leitura: a distância de stop/alvo das estratégias de referência não cobre custos mais gap
de 1 %; não há sinal negociável nesse dataset.

## Pendências
Margem/liquidação e funding no benchmark.
