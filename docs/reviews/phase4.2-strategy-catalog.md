# F4.2 — Estratégias complementares e composição: checkpoint, revisão e smoke

Incremento na `main`, a partir de `e9b997b`. Prompt:
[04.2-strategy-catalog.md](../roadmap/prompts/04.2-strategy-catalog.md).
Especificação: [STRATEGIES.md](../STRATEGIES.md). Estado: ver [Decisão](#decisão).

## Escopo entregue

Em `src/quantcore/strategy` (sem API, adaptadores ou rede):

- `contracts.py`: `StrategyDecision` v2. Acrescenta:
  - `nature` em cada `EvidenceRef`;
  - `peer_inputs` (janelas dos pares lidos por regra transversal, visíveis no corte e
    contadas na disponibilidade);
  - reason codes da F4.2;
  - `HYPOTHESIS_NOTE`, obrigatória exatamente quando a decisão consumiu evidência
    `hypothesis`.
- `engine.py`:
  - `Requirement` com `horizon`, `foreign_inputs` e `accepts_hypothesis`;
  - `StrategyDefinition` com `applicable_regime` e `maturity`, e recusa de hipóteses de
    manipulação. As guardas valem também para requisitos derivados de parâmetros;
  - `PeerSeries`, e a exceção `Abstain` para abstenção com motivo declarado;
  - evidência `hypothesis` sem aceite explícito vira `evidence_unqualified`;
  - entradas estrangeiras restritas à mesma origem (venue, mercado, instrumento, fonte
    e unidade), com uma entrada da própria série no passo da decisão;
  - toda entrada precisa terminar no último limite do seu passo até a última barra
    (`evidence_stale:<método>/lagged`);
  - erro do chamador nas barras dos pares (ordem, cadência, barra após o corte) levanta
    exceção.
- `complementary.py`: as seis estratégias e `complementary_evidence`. Os detalhes
  estão na tabela do [STRATEGIES.md](../STRATEGIES.md#catálogo-complementar-f42-complementarypy).
  - `volatility-squeeze@1`, `mtf-confirmation@1`, `divergence@1`, `volume-spike@1` e
    `market-rotation@1` são de referência;
  - `liquidity-sweep@1` é `hypothesis`;
  - na rotação, o universo é declarado nos parâmetros (entra no fingerprint) e precisa
    vir completo.
- `composition.py`: `CompositionSpec` v1 congela membros com maturidade, fingerprint do
  registry, política e instante de vigência. `compose` aceita uma decisão por membro e
  registra concordância, populações e evidências compartilhadas, sem somar score nem
  decidir risco.
- `registry.py`: `catalog_registry(include_hypotheses=False)`. `default_registry()`
  continua com as quatro da F4.1.

Defaults de desenvolvimento fixados antes de qualquer avaliação. Nenhum parâmetro foi
ajustado depois do smoke.

## Testes

`tests/test_strategy_complementary.py` tem 24 testes sintéticos
(`pytest.mark.synthetic`). Por estratégia:

- volume spike: positivo nos dois lados, sem evento (spike só de preço, só de volume ou
  nenhum), sem confirmação e tendência oposta;
- squeeze: positivo, sem compressão com o mesmo evento, sem rompimento e rompimento
  velho;
- liquidity sweep: os dois lados, pool rompido, tendência oposta, nota de hipótese e
  exclusão do registry de referência;
- divergência: frescor no limite exato, não confirmada, sem evento e conflitante;
- rotação: os dois lados, rank não extremo, excesso insuficiente, empate, universo no
  fingerprint, membro ausente, não declarado, de outra venue, fonte ou unidade, curto,
  com gap ou repetido, série fora do universo, e erros do chamador;
- MTF: alinhado, horizonte errado, desalinhado, sem gatilho, outra venue ou fonte e
  horizonte maior defasado.

Gerais:

- evidência `hypothesis` sem aceite;
- definição com hipótese de manipulação, direta ou derivada;
- maturidade incoerente e regime vazio;
- evidência posterior e ordem embaralhada sem efeito;
- contrato v2 com a nota de hipótese;
- composição: evidência compartilhada e uma população, ordem, membros faltando ou
  repetidos, registry alterado, instante de vigência, conflito (`abstain`/`priority`)
  e nota de hipótese.

Os 29 testes da F4.1 continuam passando sem alteração.

## Revisão independente

Subagente separado (2026-12-06), sem revisor humano, com reprodução própria em scripts
fora do repositório. Achou dois bloqueantes, ambos corrigidos com teste:

- **B1 (corrigido)** A rotação usava como universo o que o chamador passasse, fora do
  fingerprint. A decisão não registrava os pares, e dava para escolher o universo
  depois do resultado: tirar DOGE transformava `no_signal` em `signal`. Agora o
  universo é declarado em `MarketRotationConfig.universe` (chaves de série ordenadas).
  Um membro ausente dá `universe_insufficient:<inst>`, um par não declarado dá
  `universe_incomparable:<inst>`, e as janelas lidas ficam em `peer_inputs`.
- **B2 (corrigido)** `foreign_inputs` aceitava qualquer série do mesmo instrumento,
  inclusive OKX ou fonte não qualificada, e a rotação não comparava a fonte. Agora a
  origem precisa ser a mesma, e a rotação só aceita chaves declaradas.

Não bloqueantes, todos corrigidos:

- N1: componente de horizonte maior defasado era aceito;
- N2: erro do chamador nos pares virava `input_domain`;
- N3: `requirements()` sobrescrito escapava das guardas;
- N4: composição sem instante de vigência, sem maturidade e sem nota de hipótese.

O motivo `excess_below_threshold` foi separado de `rank_not_extreme`. Os scripts do
revisor confirmaram as correções (R1, R2 e R4 agora abstêm ou levantam erro).

O instante de vigência da composição é declarado, não provado. A garantia depende de
guardar o spec antes do primeiro uso (limitação registrada).

## Smoke

`scripts/smoke_strategies_f42.py`, só pesquisa e simulação. Usa uma cópia do banco da
F3.5 com SOL, BNB e XRP 5m baixados em 2026-12-06 pela CLI de backfill: 17.568 velas
por símbolo, sem gaps. Arquivo `.artifacts/phase4.2/spot.sqlite`, sha256 `0657b7b2…`.

Detalhes:

- Binance Spot 5m de BTC, ETH, SOL, BNB e XRP, de 2026-10-05 a 2026-12-05;
- visibilidade assumida no fechamento + 2 s;
- hora agregada das mesmas velas (uma população);
- velas Spot seguem bloqueadas para uso confirmatório (gate 1.6);
- registry com as dez estratégias, MTF com horizonte de 60 min e universo da rotação
  com os cinco símbolos;
- composição congelada antes do primeiro corte.

Foram 7.240 cortes horários (1.448 por símbolo). Saída em
`.artifacts/phase4.2/smoke-strategies.json`, sha256 `99588c96…`.

| Estratégia | signal | Principais motivos de no_signal ou abstenção |
| --- | --- | --- |
| volatility-squeeze | 94 | no_breakout 6.412, volatility_not_compressed 5.122, breakout_not_fresh 428 |
| mtf-confirmation | 264 | higher_timeframe_not_aligned 6.914, evidence_contradiction 2.175, abstenção 55 (warm-up da hora) |
| divergence | 323 | no_event 5.749, event_not_fresh 845, not_confirmed 678 |
| volume-spike | 24 | no_event 7.211 |
| liquidity-sweep (hipótese) | 46 | no_event 7.191 |
| market-rotation | 611 | rank_not_extreme 4.344, excess_below_threshold 2.285 |
| F4.1 (referência) | breakout 319, trend 1.321, mean-reversion 42, momentum 4.321 | como na F4.1 |

- Replay com evidência posterior e ordem invertida: 7.240 de 7.240 idênticos.
  Composição na ordem inversa: 7.240 de 7.240 iguais.
- Composição, política `abstain`: 4.424 consensos, 2.533 cortes sem sinal e 283 com
  direções opostas. Na política `priority`, os 283 se resolvem por prioridade.
  Todos os consensos têm uma única população. Distribuição dos membros concordantes:
  1 em 2.819, 2 em 1.092, 3 em 405, 4 em 98 e 5 em 10. 1.268 compartilham evidência e
  24 levam a nota de hipótese.
- Pares simultâneos mais comuns: momentum + trend-following 1.260, rotação + momentum
  456 e breakout + momentum 291. Squeeze e breakout coincidiram 94 vezes, ou seja,
  sempre que o squeeze sinalizou, como esperado pela evidência compartilhada.
- Com a Market Fusion v1 de cada corte, os sinais caíram de 7.365 para 1.218. Os
  bloqueados viraram abstenção (`fusion_risk_block` ou `fusion_direction_conflict`).
  Na F4.1, só com tendência, momentum e rompimento, a fusão bloqueou 100 %. Aqui a
  fusão recebeu também volatilidade, divergência e anomalias. A causa da diferença não
  foi investigada e fica pendente.
- Toque das referências em 12 barras (stop primeiro / alvo primeiro / nenhum), só
  descritivo:

  | Estratégia | Stop primeiro | Alvo primeiro | Nenhum |
  | --- | --- | --- | --- |
  | squeeze | 26 | 39 | 29 |
  | MTF | 78 | 83 | 102 |
  | divergência | 118 | 63 | 142 |
  | spike | 11 | 9 | 4 |
  | sweep | 12 | 8 | 26 |
  | rotação | 195 | 119 | 295 |

  Amostras pequenas e cortes não independentes. Não há evidência de eficácia.
- Benchmark (Windows, Python 3.14.4): avaliar as dez estratégias levou p50 11,1 ms,
  p95 16,5 ms e p99 18,1 ms por corte, sem contar a construção das evidências.

## Gate

`python scripts/check.py` no venv do Windows (Python 3.14.4), 2026-12-06. Todos com
saída 0:

- validação de perfis e skills;
- Ruff lint e formato;
- mypy em 121 arquivos;
- 992 testes (952 rastreados, sem os `utc_*` não commitados);
- pip check.

Registro em `.artifacts/phase4.2/check.log`. Depois do gate só mudou o script de smoke
(contagem da nota de hipótese), revalidado com Ruff.

## Limitações e pendências

- Todas as estratégias leem uma única população (velas Spot de uma venue).
  Concordância entre elas não é suporte independente.
- Pendentes por dados:
  - sweep confirmado por trades e book (coleta simultânea, pendência 03.6);
  - confirmação por derivativos e cross-venue (USD-M confirmatório, ADR 0008, ou
    segunda venue qualificada);
  - rotação por fusão ou setores.
- `liquidity-sweep@1` é hipótese até a validação causal da F5.
- O instante de vigência da composição é declarado. Prova de anterioridade exige
  armazenamento append-only (05.1).
- Resolvido em 2026-12-07: o efeito da fusão v1 mudou porque a divergência elevou a
  cobertura a 0,5 e removeu `risk_limit:quality`, enquanto a fusão seguia abstida por
  `single_observation_population` (e `material_conflict` em 690 sinais). A Strategy
  Engine só bloqueava `risk_limit:*`. Agora qualquer abstenção bloqueia
  (`fusion_abstained:<motivo>`); gate com 992 testes e smoke repetido com 0 de 7.365
  sinais sob a fusão (`.artifacts/fusion-gate/smoke-strategies.json`, sha256 `85c03a08…`).
- Seguem da F4.1:
  - `known_at` na evidência;
  - parâmetros da evidência não fixados pela estratégia;
  - sinal repetido sem renovação.

## Decisão

F4.2 `verified` para pesquisa e simulação. As seis estratégias pedidas foram
implementadas, a de hipótese está segregada, as pendências por dados estão
explicitamente bloqueadas e a composição está versionada. A revisão independente não
deixou bloqueante aberto, e o gate e o smoke estão registrados. Próximo: 04.3.
