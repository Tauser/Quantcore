# Gate F5 — execução simulada causal e pesquisa controlada

Critério ([GATES.md](../governance/GATES.md)): execução simulada causal, custos, métrica independente,
pesquisa controlada. Aprovado **para pesquisa**, sem aprovar nenhuma estratégia.

| Incremento | Evidência |
| --- | --- |
| 05.1 replay causal | `known_at`, modos observado/reconstruído, paridade exata e retomada; [checkpoint](phase5.1-causal-replay.md) |
| 05.2 execução | ledger reconciliável, custos, vela ambígua contra a carteira; [checkpoint](phase5.2-execution-simulator.md) |
| 05.3 desempenho | métricas independentes, bootstrap, benchmarks, manifesto com hash; [checkpoint](phase5.3-performance.md) |
| pré-05.4 | margem de gap de entrada e trava de preço: o smoke rejeita todos os sinais, sem afrouxar pisos |
| 05.4 event study | protocolo congelado, controles, placebos, correção, holdout; [checkpoint](phase5.4-event-study.md) |

Gate de código: 1.226 testes, Ruff, mypy, pip check no Windows (Python 3.14.4).

Limites que seguem abertos: nenhum dado observado e qualificado com amostra para confirmar; os três
estudos reais são inconclusivos por amostra; as estratégias de referência não cobrem custos mais gap;
USD-M segue `research_only`. A F6 pode começar sobre a infraestrutura, mas qualquer seleção de modelo
precisa de dados prospectivos antes de qualquer alegação.
