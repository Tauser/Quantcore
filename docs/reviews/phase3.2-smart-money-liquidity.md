# F3.2 — Smart Money e liquidez: checkpoint, revisão e smoke

Incremento na `main`, a partir de `7570ed5`. Prompt:
[03.2-smart-money-liquidity.md](../roadmap/prompts/03.2-smart-money-liquidity.md).
Estado: `verified` (ver [Decisão](#decisão)). Este documento não é o gate integrado da Fase 3.

## Escopo entregue

Quatro módulos novos em `quantcore.intelligence`, sem API, rede ou adaptadores. Todos
publicam o `MarketEvidence` da F3.1, com vocabulário fechado de estados, abstenção
`unknown` e validade de dois passos.

- **Janelas** (`flow_window.py`).
  - `FlowWindow` divide uma seleção de trades qualificada (F2.3) em buckets fechados
    de passo fixo. Só entram trades com recibo visível no corte e buckets que fecham
    até o corte. Bucket vazio fica vazio, sem imputação.
  - A cobertura vem dos trades usados: lacuna de IDs dentro do intervalo observado,
    conflitos de entrega e classificação RPI.
  - A cobertura precisa alcançar o fim do último bucket. `coverage_watermark` dá o
    último trade visível no corte; sem marca d'água, exige-se trade no último bucket.
  - `BookWindow` amostra, a cada passo, a última view qualificada visível naquele
    instante. View vencida, não sincronizada ou cruzada vira amostra ausente. Só a
    sequência contígua final é usada, como o segmento da F3.1.
  - `classify_windows` aplica a abstenção uniforme. Entrada USD-M recebe a nota
    `research_only` (ADR 0008) na explicação.
- **Fluxo de trades** (`flow_trades.py`): pressão, absorção candidata, possível
  liquidity sweep, acumulação/distribuição e divergência spot/futures.
- **Livro** (`flow_book.py`): desequilíbrio e concentração de profundidade visível,
  e resiliência pós-choque.
- **Externos e liquidações** (`flow_external.py`).
  - ETF, stablecoins, carteiras e netflow de exchanges têm só o contrato. Ele sempre
    se abstém como `unavailable`, reservado para a F8.
  - Liquidações observadas têm `nature="observed"`, cobertura `sampled` declarada e
    `research_only`.
- **Dupla contagem** (`evidence.overlapping_evidence`): aponta pares de evidências que
  consumiram a mesma população em janelas sobrepostas. Trades e aggTrades do mesmo
  instrumento contam como uma população (`binance-executions`).

## Padrões como regras operacionais

O delta é `(compra agressora − venda agressora) / volume total`, em base, sobre os
buckets fechados. A concordância é a fração de buckets ativos (com trade) cujo delta
tem o sinal da janela. Limiares são padrões de desenvolvimento, fixados antes de
qualquer avaliação. Em todos os casos, a invalidação é a reclassificação num corte
posterior e o vencimento em `valid_until`.

**Pressão** (`flow-pressure` v1, `inferred`)
- Janela: buckets fechados.
- Regra: |delta| ≥ 0,20. Persistente se a concordância for ≥ 0,60 e nenhum bucket
  carregar mais de 0,50 do delta líquido; senão, frágil.
- Confirmação: concordância entre buckets.
- Alternativas e falsos positivos: liquidações, hedge ou perna de arbitragem, fluxo
  espelhado em outra venue. Um único bloco grande vira `fragile`.

**Absorção candidata** (`absorption-candidate` v1, `hypothesis`)
- Janela: buckets fechados.
- Regra: |delta| ≥ 0,30, concordância ≥ 0,60 e progresso absoluto do VWAP (do
  primeiro ao último bucket ativo) ≤ 0,5 da mediana da amplitude dos buckets.
- Denominador: amplitude mediana, o que adapta a regra ao regime de volatilidade.
- Confirmação: persistência do delta.
- Invalidação: progresso acima do limite.
- Alternativas e falsos positivos: reposição passiva ou iceberg, cancelamentos, outra
  venue, latência. Amplitude mediana nula leva a abstenção `domain`.

**Possível liquidity sweep** (`liquidity-sweep-candidate` v1, `hypothesis`)
- Janela: `lookback` buckets de faixa prévia, um bucket de sonda e `confirm` buckets.
- Regra: a sonda ultrapassa a máxima ou a mínima prévia com delta ≥ 0,20 no sentido
  dela.
- Confirmação: o último preço do período de confirmação volta à faixa. Empate no nível
  conta como volta. Se o preço segue além, o estado é `breakout_*_held`.
- Falsos positivos: um rompimento genuíno que retoma depois e o livro raso.
- Sem afirmação sobre stops, intenção ou manipulação.

**Acumulação/distribuição** (`accumulation-distribution-hypothesis` v1, `hypothesis`)
- Janela: buckets fechados.
- Regra: o efficiency ratio dos preços de fechamento dos buckets ativos fica ≤ 0,30
  (preço em faixa) e o delta é ≥ 0,15 com concordância ≥ 0,60. Com preço direcional,
  o estado é `not_range_bound`.
- Alternativas: hedge, rebalanceamento de estoque, fluxo espelhado. Compartilha a
  entrada com pressão e absorção, então as três não se somam.

**Spot/futures** (`spot-futures-flow-divergence` v1, `inferred`)
- Janela: mesma, com limites de bucket idênticos nas duas.
- Regra: direção de cada mercado com |delta| ≥ 0,20. Sinais opostos geram contradição.
- Medições: cobertura de cada lado, notional em moeda de cotação.
- É comparação descritiva, sem lead-lag nem causalidade.

**Profundidade** (`book-depth-imbalance` v1, `inferred`)
- Janela: amostras do livro.
- Regra: mediana do desequilíbrio top-N em base ≥ 0,20 em módulo.
- Ressalvas registradas: cotação pode ser cancelada; banda fora do envelope do
  snapshot; HHI do lado pesado ≥ 0,50; sinal mantido em menos de 0,60 das amostras.
  Também se publica a idade da view no instante da amostra, que é o atraso de
  conhecimento.

**Resiliência pós-choque** (`post-shock-resilience` v1, `inferred`)
- Choque: profundidade top-N ≤ 0,5 da mediana das 10 amostras anteriores, ou spread
  ≥ 3× a mediana. Usa-se o início de choque mais recente.
- Recuperação: profundidade ≥ 0,8 e spread ≤ 1,5× a base em até 5 amostras.
- Estados: `resilient`, `recovering` (prazo ainda aberto) ou `not_recovered`.
- A queda é variação líquida visível: trades, cancelamentos e novas ordens não são
  separados, e a queda nunca é chamada de cancelamento.

**Liquidações observadas** (`liquidations-observed` v1, `observed`)
- Regra: participação do volume executado em ordens SELL (long liquidado) ≥ 0,70
  gera `long_dominant`; em BUY (short), `short_dominant`; caso contrário, `mixed`.
- Sem ordem observada, o estado é `none_observed`, sempre com a nota de amostragem.
  Ordens sem execução levam a abstenção.
- Não há estimativa de concentração, heatmap nem posições.

Nenhum método atribui fluxo a instituições, baleias ou manipulação, nem infere
identidade pelo tamanho de trade ou de cotação.

## Cobertura do prompt 03.2

| Item | Situação | Onde |
| --- | --- | --- |
| CVD/delta, trades e livro como evidências de fluxo | Atendido: delta por bucket na janela; o CVD da F2.3 segue como feature | `flow_window.py`, `flow_trades.py` |
| Volume profile | Parcial: o profile da F2.3 não alimenta nenhuma regra; a concentração temporal (`max_bucket_volume_share`) e o HHI do livro ficam publicados | — |
| Absorção candidata, desequilíbrio, persistência/fragilidade | Atendido | `flow_trades.py` |
| Profundidade, resiliência pós-choque, concentração | Atendido | `flow_book.py` |
| Possíveis sweeps, acumulação/distribuição | Atendido como hipótese | `flow_trades.py` |
| Divergência spot/futures | Atendido (USD-M `research_only`) | `classify_spot_futures` |
| Regra, janela, denominadores, confirmação, invalidação, alternativas, falsos positivos | Atendido | seção anterior e explicações |
| Sem identidade/intenção; remoção líquida ≠ cancelamento | Atendido | docstrings, explicações, testes |
| Cobertura RPI e amostral explícita | Atendido: código RPI, participação RPI conhecida, IDs ausentes, registros, amostras ausentes | `coverage_measurements`, `require_rpi_reported` |
| ETFs, stablecoins, carteiras, exchanges | Contrato com estado ausente, reservado para F8 | `external_flow_evidence` |
| Liquidações observadas separadas de estimativas; sem heatmap | Atendido; sem estimativa implementada | `classify_liquidations` |
| Testar gaps, cenários alternativos, regimes, atraso, dupla contagem | Atendido | 30 testes `synthetic` |
| Smoke real e limites | Atendido | seções abaixo |

## Revisão independente (2026-12-05)

Feita por um subagente Claude numa sessão separada da implementação. Não houve
revisor humano. As correções foram escritas pelo implementador e estão cobertas por
testes e pelo gate, sem segunda revisão.

**Bloqueantes (corrigidos)**

- **B1.** Com `stale_after` maior que a validade, uma janela `valid` fazia o contrato
  levantar exceção em vez de abster. Agora `stale_after` fica limitado à validade (2)
  e `classify_windows` também se abstém como `stale` se a evidência já estiver vencida.
- **B2.** Uma queda no fim da janela passava como fluxo zero válido. Agora a cobertura
  precisa alcançar o último bucket (marca d'água ou trade no último bucket). O smoke
  real confirmou o problema: com buckets de 2 s, os recibos chegavam cerca de 4 s
  depois, e os resultados do primeiro smoke usavam buckets finais incompletos. Foram
  refeitos com buckets de 5 s e corte 8 s após a janela.
- **B3.** Faltava a documentação de limites. É este documento.

**Não bloqueantes corrigidos**

- Unidade do notional spot/futures em moeda de cotação.
- Cobertura e notas RPI no spot/futures e no sweep.
- Empate no nível do sweep tratado como volta.
- Lacuna de ID só no bucket aberto não invalida mais os buckets fechados.
- Ordem de liquidação sem execução leva a abstenção, não a `mixed`.
- Absorção usa progresso absoluto, então movimento adverso não conta.
- Testes reforçados: `ask_heavy`; critérios de fragilidade isolados; janelas
  disjuntas sem sobreposição; liquidação BUY e sem execução; RPI `reported`; spot/futures
  com um lado abstendo.

**Não bloqueantes abertos**

- N1. `book_window` sem views levanta `ValueError` em vez de devolver `unavailable`,
  porque sem view não há instrumento. O chamador trata a falta como erro.
- N2. `none_observed` de liquidações não tem testemunha de conexão do stream. A nota
  de amostragem aparece, mas um stream desconectado também gera `none_observed`.
- N3. `overlapping_evidence` não reconhece klines da F3.1 como a mesma população de
  execuções, porque a fonte é outra. A fusão (F3.6) precisa mapear populações.
- N4. Conflitos de entrega contam pela seleção inteira, inclusive no bucket aberto.
  Isso é conservador.
- N5. A marca d'água supõe recibos gravados em ordem de execução.
- N6. A contribuição do maior bucket pode passar de 1 quando outros buckets se opõem.
  É intencional: indica fragilidade.

## Validação

`tests/test_intelligence_flow.py`: 30 testes `synthetic`.
- Janelas e cobertura: totais exatos, bucket vazio mantido, recibo após o corte, lacuna,
  conflito, dado vencido, cobertura que não alcança o fim, lacuna só no bucket aberto,
  RPI desconhecido e reportado.
- Padrões: estados dos dois lados de cada padrão; absorção com escala de regime de
  volatilidade; sweep, rompimento mantido, sonda dos dois lados e sonda passiva;
  acumulação, distribuição e preço direcional; spot/futures alinhado, divergente e
  com um lado abstendo.
- Livro e externos: amostragem só com views visíveis; lacuna e vencimento do livro;
  profundidade; resiliência nos quatro estados e com salto de spread; fontes externas
  ausentes; liquidações dos dois lados, vencidas e sem execução.
- Dupla contagem e replay: sobreposição de trades com aggTrades e pares derivados,
  janelas disjuntas sem sobreposição, replay por fingerprint.

Gate no Linux (cloud, Python 3.14.6): Ruff ok, mypy sem erros novos (os três de
`type: ignore` específicos do Windows são a linha de base), 785 testes ok. O gate do
Windows está em [Gate](#gate-no-windows).

### Smoke real

Comando:

```
./.venv/Scripts/python.exe scripts/smoke_flow.py --spot .artifacts/audit-2.3/spot.sqlite --usdm .artifacts/audit-2.3/usd-m-futures.sqlite --liquidations .artifacts/audit-2.4/stream.sqlite
```

Usa os snapshots auditados da F2.3, com SHA-256 conferido pelo script (`a744b708…`
Spot e `c6fc6478…` USD-M), e o stream da F2.4 (`34a7eab3…`), sempre sobre cópias.

| Parâmetro | Valor |
| --- | --- |
| Janela de trades | 19:35:52–19:36:22 UTC de 2026-11-30, buckets de 5 s |
| Corte | 19:36:30 |
| Sweep | `lookback` 3, `confirm` 1 |
| Livro | amostras a cada 0,5 s, idade máxima 10 s |

| | BTC Spot | BTC USD-M | ETH Spot | ETH USD-M |
| --- | --- | --- | --- | --- |
| Trades usados; IDs ausentes; RPI | 1.983; 0; unknown | 1.780; 1; reported | 601; 0; unknown | 1.652; 0; reported |
| Marca d'água | 19:36:24,4 | 19:36:21,3 | 19:36:23,8 | 19:36:23,7 |
| Pressão | sell_fragile (delta −0,61) | gap | buy_fragile (0,57) | sell_fragile (−0,59) |
| Absorção | none | gap | none | none |
| Sweep | none | gap | breakout_down_held | breakout_down_held |
| Acum./distrib. | not_range_bound | gap | not_range_bound | not_range_bound |
| Profundidade | warm_up (6 amostras) | gap | bid_heavy (0,40) | balanced (−0,16) |
| Resiliência | warm_up | gap | no_shock | no_shock |

Spot/futures: BTC se absteve (`gap` no USD-M). ETH deu `spot_buy_futures_sell`, com
notional spot de 71 mil USDT contra 2,25 milhões no futuro. Com tolerância de 0,1% de
IDs ausentes, o BTC USD-M passa a `insufficient`, porque a marca d'água (19:36:21,3)
não alcança o fim da janela. Liquidações BTC: 2 ordens BUY, 0,569 BTC executado,
`short_dominant`. Fontes externas: as quatro `unavailable`.

Os totais por bucket bateram com a soma independente dos trades brutos, e o replay com
a ordem invertida gerou fingerprints idênticos. A varredura de pressão em janelas de
15 s a cada 5 s deu de 4 a 6 abstenções por série, por janelas anteriores ao início
dos dados, a cobertura ou a lacuna.

**Limites do smoke**
- São cerca de 40 s de trades e de 5 a 20 s de livro.
- As views do livro chegam ao armazenamento com 5 a 6 s de atraso. Por isso o BTC
  Spot só tem 6 amostras contíguas e se abstém.
- Os recibos de trades chegam cerca de 4 s depois da execução.
- Candles e trades Spot seguem com as restrições do gate 1.6 e da F2.3. USD-M é
  `research_only` (ADR 0008).
- Nada aqui é confirmatório nem mede capacidade preditiva.
- A saída completa fica em `.artifacts/phase3.2/smoke-flow.json`, que não é versionado.

## Gate no Windows

Em 2026-12-05, Python 3.14.4, `scripts/check.py` depois das correções da revisão:
validação estática ok, Ruff lint ok, Ruff format ok (357 arquivos), mypy sem erros em
96 arquivos, pytest com 825 testes ok e pip check ok. Os 825 incluem 40 testes de
`tests/test_utc_timestamp.py` e `tests/test_utc_window.py`, não rastreados e fora deste
incremento; sem eles, 785 ok, sendo 30 de `test_intelligence_flow.py`.

O smoke no Windows terminou com código 0 e gravou `.artifacts/phase3.2/smoke-flow.json`.
Depois da execução, as três entradas mantinham os SHA-256 auditados (`a744b708…`,
`c6fc6478…`, `34a7eab3…`).

## Decisão

Os critérios de aceite estão cumpridos:
- as evidências de liquidez e fluxo são verificáveis contra somas independentes e por
  replay;
- elas se abstêm com cobertura ruim, como mostraram o smoke e os testes;
- os padrões são classificados como hipótese, sem alegação de identidade ou
  manipulação.

Não sobra achado bloqueante. Registro `verified` para a F3.2, com as ressalvas: não
houve revisor humano, as correções não passaram por segunda revisão e os não
bloqueantes N1–N6 ficam abertos.

## Pendências

- Não bloqueantes N1–N6.
- Fluxos externos reservados para F8.
- Estimativa de concentração de liquidações não implementada, sem heatmap.
- Volume profile ainda não usado como regra.
- Amostras mais longas e coleta com menor atraso de gravação.
