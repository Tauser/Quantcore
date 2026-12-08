# Performance Engine e experimentos reproduzíveis (F5.3)

Pacote `quantcore.performance`. Resultados são **simulados** (pesquisa); nada aqui mede
desempenho real e nenhum relatório aprova uma estratégia (`approval = not_assessed`).

| Módulo | Conteúdo |
| --- | --- |
| `contracts.py` | `PerformanceSpec` (período, anualização, taxa livre de risco, mínimos, confiança, seed), `EquityPoint`, `Metric` (valor ou motivo de indefinição), `Interval`, `Trade` |
| `trades.py` | round trips (flat a flat) dos fills, custo médio duas vezes (preço do fill e de referência): bruto − slippage − taxas + funding = líquido; MAE/MFE em resolução de barra (limite superior) |
| `metrics.py` | retorno bruto/líquido, drawdown (profundidade, duração, recuperação), Sharpe, Sortino, Calmar, hit rate, Profit Factor, expectancy, exposição, turnover, custos, orçamento de risco |
| `bootstrap.py` | bootstrap estacionário (retornos dependentes) e i.i.d. (trades), percentil, seed |
| `benchmark.py` | buy-and-hold igual-ponderado com os mesmos custos, caixa e exposição equivalente (ex post, descritivo) |
| `experiment.py` | manifesto (versões, parâmetros, janela, universo, seed, grupos declarados), relatório com hash, `reproduces`, `compare_reports` |

## Convenções

- Retorno por período: `equity[t]/equity[t-1]-1`; amostras exatamente a um período.
- Anualização: 365 dias; só com janela ≥ `min_annualization_window`, senão indefinida.
- Sharpe: excesso sobre taxa linear por período, desvio amostral (n−1). Sortino: downside deviation alvo sobre N.
- Indefinidos explícitos: sem trade, sem perda, volatilidade zero, janela curta, amostra pequena (`small_sample`).
- Grupos (lado, rótulo de entrada) são declarados no manifesto e todos reportados; `comparisons` conta o que foi olhado, sem correção.
- `aligned_risk_policy` (em `execution/links.py`) iguala o custo por lado da política de risco ao do simulador; sem livro usa o meio spread do modelo.

## Limitações

Trades sobrepostos violam a premissa i.i.d.; posições abertas ficam fora das estatísticas de trades; funding e liquidações de margem não entram no benchmark nem em `gross_equity_points`; o smoke é só spot.
