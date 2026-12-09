# Fusão contextual e estudos ampliados (F8.5)

Pacote `quantcore.context`. A fusão contextual `fusion-context/v1` **não substitui** a Market Fusion
(F3.6): usa o resultado dela como uma família e soma macro, cadeia e notícias. A saída é uma leitura
ordinal (favorável, neutra, desfavorável ou abstenção), nunca probabilidade, sinal ou previsão.

| Módulo | Conteúdo |
| --- | --- |
| `fusion.py` | `assess`, `freeze_weights`, `rank`: famílias, pesos congelados por hash, um voto por população, contradições, risco de evento, cobertura e abstenção |
| `adapters.py` | evidência de cada família a partir de 8.1 (macro), 8.2 (cadeia), 8.3 (notícias) e F3.6 (mercado), com as convenções de direção declaradas; `upcoming_events` |

## Regras

- **Dependência**: cada evidência declara sua `população`; uma população vota uma vez por família
  (série e proxy, duas maturidades da curva, republicações). Duplicatas vão para `discarded`.
- **Pesos**: por família, declarados e congelados por hash *antes* de qualquer avaliação fora da amostra;
  `assess(..., evaluation_start=...)` recusa pesos congelados depois. Padrão: mercado 0,4, macro 0,3,
  notícias 0,2, cadeia 0,1. Revisão de pesos só em desenvolvimento.
- **Fontes opcionais**: nenhuma família é obrigatória; exigem-se `MIN_FAMILIES = 2` cobertas e ao menos
  uma com direção, senão abstenção com os motivos. Faltantes são listadas. Ranking só entre avaliações
  com as mesmas famílias (`not_comparable:different_families` nos demais).
- **Direções são convenções de desenvolvimento, não achados**: juros/inflação/dólar/VIX em alta =
  desfavorável; índices de ações, balanço do Fed e M2 em alta = favorável; payroll, desemprego e petróleo
  = neutros (sinal ambíguo). Cadeia é contexto neutro. Notícias só contam se a fonte é a própria parte ou
  há confirmação independente; falha/insolvência = desfavorável; alegações não confirmadas e disputadas
  ficam de lado e nomeadas.
- **Contradição**: famílias com sinais opostos e força ≥ 0,5 são reportadas, não promediadas.
- **Risco de evento**: releases listados *antes* do corte e dentro do horizonte; halving só como estimativa.

## EH-04 e as demais hipóteses

`eh04_protocols` pré-registra a volatilidade na hora seguinte aos releases de payroll e CPI, sem
consenso nem surpresa. O horário oficial (08:30 ET) é premissa declarada (as fontes dão só a data);
com histórico lido depois, o estudo é retrospectivo e o veredito fica limitado a `inconclusive`.
`EXTENSIONS` dá o estado de cada hipótese: EH-04 `protocol_ready_exploratory`; EH-01 e EH-06
`not_assessable` (sem histórico de primeira observação); EH-02 `not_assessable_sample` (quatro halvings,
dois com candles). A versão direcional ou de surpresa do EH-04 segue bloqueada: sem consenso anterior.

## Limites

- Direções e pesos não foram validados; qualquer avaliação fora da amostra precisa de dados prospectivos
  e dos pesos congelados antes.
- A Market Fusion v1 se absteve em todos os cortes reais: a família de mercado ficou ausente no smoke.
- Revisão OOS de pesos, duplicação em escala e eventos conflitantes só com dados acumulados.
