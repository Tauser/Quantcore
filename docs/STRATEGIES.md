# Estratégias e sinais

O Strategy Engine (F4.1, `src/quantcore/strategy`) avalia, para uma série e um corte
UTC, apenas o que estava disponível naquele instante, com estratégia e parâmetros
versionados. A saída é `signal`, `no_signal` (insumos válidos, condições não
atendidas) ou `abstained` (insumos inutilizáveis). Não há tamanho de posição, ordem,
aprovação de risco nem otimização: risco aprovativo é a F4.3 e execução simulada é a
F5.

## Contrato (`StrategyDecision`, versão 2)

A versão 2 (F4.2) acrescenta a natureza (`nature`) de cada evidência consumida, as
janelas dos pares lidos por regra transversal (`peer_inputs`), os reason codes do
catálogo complementar e a nota `HYPOTHESIS_NOTE`, obrigatória
exatamente quando a decisão consumiu evidência `hypothesis`. O restante é a versão 1.

Cada decisão registra:

- estratégia, versão, parâmetros e `parameters_fingerprint`;
- venue, mercado, instrumento, passo, horizonte declarado e corte (`as_of`);
- status, direção (`long`/`short`) e score técnico em `[0, 100]` (índice da regra,
  nunca probabilidade);
- condições nomeadas (satisfeita, obrigatória, detalhe) e reason codes de vocabulário
  fechado (`conditions_met`; motivos de `no_signal`; motivos de abstenção com detalhe
  após `:`);
- entradas: janela de barras (`EvidenceInput`), referências de cada barra, evidências
  consumidas (método, versão, estado, qualidade, `as_of`, disponibilidade, validade e
  fingerprint) e a avaliação da Market Fusion considerada;
- `available_at` igual à disponibilidade da entrada mais recente;
- para sinal: validade (`valid_until`, limitada pela validade de cada evidência),
  invalidação (preço do stop, expiração e mudança de estado da evidência) e
  referências simuladas (`last_close`, stop, alvo, `estimated_risk` = distância do
  stop / entrada, `reward_to_risk`).

O `decision_id` é o hash do conteúdo: mesmas entradas e versões dão o mesmo id. A
aritmética roda em contexto Decimal fixo.

## Disponibilidade e abstenção

- Barras que fecham depois do corte são erro do chamador. Barras ainda não disponíveis
  são conhecimento ausente. A sequência final contígua precisa cobrir o warm-up
  (`input_warm_up`, `input_gap`), estar atual (`input_stale`) e existir
  (`input_unavailable`).
- De cada método exigido vale a evidência mais recente com `as_of` até o corte, da
  mesma série e do mesmo passo. Evidência posterior ao corte é ignorada. Ausente,
  versão não aceita, abstenção da fonte, vencida ou duas versões diferentes no mesmo
  `as_of` levam à abstenção com o motivo.
- Uma avaliação da Market Fusion é considerada se publicada até o corte e ainda atual.
  `risk_limit:*` bloqueia o sinal (`fusion_risk_block`). Qualquer outra abstenção
  também bloqueia, com um `fusion_abstained:<motivo>` por motivo da fusão (por exemplo
  `single_observation_population` ou `material_conflict`): avaliação abstida nunca
  libera sinal. Índice direcional oposto em avaliação não abstida dá
  `fusion_direction_conflict`.
- Stop ou alvo não positivos dão `invalid_references`; ATR zero ou banda nula, `input_domain`.

## Catálogo v1 (padrões de referência, sem promessa de lucro)

Padrões de desenvolvimento escolhidos antes de qualquer avaliação. Stop a 2 ATR(14) e
alvo a 3 ATR do último fechamento, validade de 3 barras e horizonte de 12 barras,
salvo indicação.

| Estratégia | Prioridade | Regra |
| --- | --- | --- |
| `breakout@1` | 10 | `breakout_up`/`breakout_down` dos pivôs confirmados com no máximo 1 barra de idade, sem rompimentos simultâneos. Score = 100 × distância ao nível em ATR, limitado a 100. |
| `trend-following@1` | 20 | Tendência `uptrend`/`downtrend` sem contradições e momentum não oposto. Score = média das forças de tendência (ADX) e momentum. |
| `mean-reversion@1` | 30 | Regime `range` e %B de Bollinger(20, 2) ≤ 0 (compra) ou ≥ 1 (venda). Alvo na banda média. Score = 100 × \|%B − 0,5\|. |
| `momentum@1` | 40 | Momentum `positive`/`negative` sem contradições e tendência não oposta. Score = força do momentum. |

As evidências vêm dos motores da F3.1 (`standard_evidence` publica tendência,
momentum e rompimento a partir das barras visíveis).

## Registry, conflitos e ciclo

- `StrategyRegistry`: identidade única (nome, versão), ordem por prioridade e
  fingerprint do conjunto.
- `resolve` (política `1`): sinais concordantes escolhem a maior prioridade
  (`consensus`); opostos são `conflict` no modo `abstain`, ou a maior prioridade vence
  no modo `priority` se não houver empate de prioridade com lado oposto. Nunca há média
  de direções nem mistura de referências.
- `SignalCycle`: imutável. `apply` é idempotente (`duplicate`), exige cortes
  estritamente crescentes por chave, abre, repete (mantém o sinal original), reverte e
  expira; `observe` invalida o sinal quando uma barra posterior toca o stop antes da
  expiração.

## Catálogo complementar (F4.2, `complementary.py`)

Padrões de desenvolvimento fixados antes de qualquer avaliação, sem ajuste a
resultados. Cada estratégia tira o score de uma única evidência; as demais condições
são filtros, nunca votos somados. Stop a 2 ATR(14), alvo a 3 ATR, validade de 3 barras
(limitada pela validade de cada evidência) e horizonte de 12 barras, como na F4.1.

| Estratégia | Prior. | Evento observável e limiar | Confirmação | Regime aplicável | Score | Invalidação |
| --- | --- | --- | --- | --- | --- | --- |
| `volatility-squeeze@1` | 15 | `breakout_up`/`down` de pivô confirmado com idade ≤ 1 barra e fechamento além do nível | rank do ATR% 5 barras antes (`previous_rank`) ≤ 0,20 | volatilidade comprimida virando rompimento | 100 × (1 − `previous_rank`) | stop, expiração, mudança do rompimento |
| `mtf-confirmation@1` | 25 | combinação multi-timeframe `aligned_up`/`down` (horizonte maior de 60 min por padrão), sem contradições | momentum do passo da série no mesmo lado | tendência alinhada em todos os horizontes | força da combinação (horizonte mais fraco) | stop, expiração, mudança da combinação |
| `divergence@1` | 35 | divergência RSI/pivô `bullish`/`bearish`, último pivô confirmado há ≤ 3 barras | fechamento virando no sentido do sinal | qualquer; exaustão de perna | 2 × \|ΔRSI\| entre os pivôs | stop, expiração, mudança da divergência |
| `volume-spike@1` | 45 | `price_volume_spike_up`/`down` (z robustos ≥ 5 de retorno e volume na barra) | fechamento no terço do range a favor (local ≥ 0,6) | tendência não oposta | força do spike | stop, expiração, mudança do spike |
| `liquidity-sweep@1` (hipótese) | 50 | `stop_hunt_up`/`down_candidate`: sonda atravessa pool de pivôs não tomado | todos os fechamentos voltam para dentro por 2 barras | range ou tendência não alinhada com a sonda | penetração em bps (máx. 100) | stop, expiração, fechamento além do pool |
| `market-rotation@1` | 60 | maior (menor) retorno de 24 barras do universo declarado e excesso ≥ 0,5 % sobre a mediana | ranking sem empate no extremo | qualquer; transversal | excesso em bps (máx. 100) | stop, expiração, mudança de ranking |

Regras de qualificação:

- Evidência `hypothesis` só entra por requisito com `accepts_hypothesis`, e a
  estratégia passa a `maturity="hypothesis"`. Sem isso, a decisão abstém com
  `evidence_unqualified:<método>/hypothesis`. `catalog_registry()` traz só as de
  referência; `catalog_registry(include_hypotheses=True)` inclui `liquidity-sweep@1`.
- Hipóteses de manipulação da F3.4 (`transient-flow-imbalance`,
  `book-add-cancel-candidate`, `mirror-trade-candidate`) não podem alimentar
  estratégia: a definição é recusada até existir validação.
- Rotação: o universo é declarado nos parâmetros (`universe`, chaves
  `venue|mercado|instrumento|fonte|dataset|versão` ordenadas, no fingerprint), com no
  mínimo 3 membros. Sem universo, ou com membro declarado ausente, dá
  `universe_insufficient`. Par não declarado, de outra venue, mercado ou unidade, com
  janela inválida ou desalinhada dá `universe_incomparable:<instrumento>`. As janelas
  lidas ficam em `peer_inputs`. Erro do chamador nas barras dos pares levanta exceção.
- Multi-timeframe e entradas estrangeiras: só séries da mesma venue, mercado,
  instrumento, fonte e unidade (agregados). Uma entrada precisa ser a série da decisão
  no seu passo e terminar na última barra visível; as demais precisam terminar no
  último limite do seu passo até essa barra, senão `evidence_stale:<método>/lagged`.
- Contradições que são alternativas declaradas (`alternative: ...`, nota SMC/ICT) não
  bloqueiam; contradições próprias bloqueiam.

Dupla contagem: a divergência já lê o RSI, então não exige momentum; a combinação
multi-timeframe já contém a tendência do passo, que não é exigida de novo;
`volatility-squeeze@1` e `breakout@1` compartilham a evidência de rompimento, e a
composição registra isso.

### Matriz estratégia → features e qualidade

| Estratégia | Evidências (método@versão) | Natureza | Qualidade exigida | Fonte no smoke |
| --- | --- | --- | --- | --- |
| breakout@1 | breakout-retest-pivots@1 | inferred | valid, atual, mesma série | velas Spot 5m (research_only) |
| trend-following@1 | trend-adx-efficiency@1, momentum-rsi-roc@1 | inferred | idem | idem |
| mean-reversion@1 | trend-adx-efficiency@1 + Bollinger das barras | inferred | idem | idem |
| momentum@1 | momentum-rsi-roc@1, trend-adx-efficiency@1 | inferred | idem | idem |
| volatility-squeeze@1 | volatility-atr-rank@2, breakout-retest-pivots@1 | inferred | idem | idem |
| mtf-confirmation@1 | trend-multi-timeframe@1, momentum-rsi-roc@1 | inferred | idem; componentes válidos e atuais | 5m + 1h agregada das mesmas velas |
| divergence@1 | divergence-rsi-pivots@1 + pivôs das barras | inferred | idem | velas Spot 5m |
| volume-spike@1 | price-volume-spike@1, trend-adx-efficiency@1 | inferred | idem | idem |
| liquidity-sweep@1 | stop-hunt-candidate@1 (hypothesis), trend-adx-efficiency@1 | hypothesis | idem + aceite explícito | idem |
| market-rotation@1 | barras da série e dos pares | observed | janelas válidas e alinhadas | 5 símbolos Spot 5m |

### Pendentes por dados

- Varredura de liquidez com fluxo real (sweep de trades e profundidade da F3.2): exige
  coleta simultânea de trades, book e velas (pendência da 03.6).
- Confirmação por derivativos (funding, OI, premium) e por cross-venue: exige USD-M
  confirmatório (ADR 0008) ou segunda venue qualificada; hoje `research_only`.
- Rotação por setores ou fatores e por ranking da Market Fusion: a fusão v1 abstém em
  dados de uma venue.
- Validação de `liquidity-sweep@1` e de qualquer hipótese: F5 (backtest causal).

## Composição (`composition.py`, versão 1)

`composition_spec(registry, effective_from, policy)` congela membros
(`nome@versão#fingerprint dos parâmetros/maturidade`), fingerprint do registry,
política de conflito e instante de vigência. `compose` recusa decisões anteriores a
esse instante e registry diferente do congelado. Também exige exatamente uma decisão
por membro, para que nenhum membro saia depois de visto o resultado, e resolve pela
política. O instante é declarado, não provado. O resultado lista os
membros que concordam com o sinal escolhido, as populações de observação por trás
deles (`independent_support`) e as evidências que eles compartilham. Concordância na
mesma população não é confirmação independente. Nada soma score, dimensiona posição
ou aprova risco: isso é a F4.3. A nota de hipótese é propagada quando um membro
concordante consumiu evidência `hypothesis`.

Testes e evidências: [checkpoint F4.1](reviews/phase4.1-strategy-contracts.md) ·
[checkpoint F4.2](reviews/phase4.2-strategy-catalog.md).
