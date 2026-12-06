# Estratégias e sinais

O Strategy Engine (F4.1, `src/quantcore/strategy`) avalia, para uma série e um corte
UTC, apenas o que estava disponível naquele instante, com estratégia e parâmetros
versionados. A saída é `signal`, `no_signal` (insumos válidos, condições não
atendidas) ou `abstained` (insumos inutilizáveis). Não há tamanho de posição, ordem,
aprovação de risco nem otimização: risco aprovativo é a F4.3 e execução simulada é a
F5.

## Contrato (`StrategyDecision`, versão 1)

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
  `risk_limit:*` bloqueia o sinal (`fusion_risk_block`), e índice direcional oposto em
  avaliação não abstida também (`fusion_direction_conflict`).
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

Testes e evidências: [checkpoint F4.1](reviews/phase4.1-strategy-contracts.md).
