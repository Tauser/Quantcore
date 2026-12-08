# Event Study Engine (05.4)

Pacote `quantcore.eventstudy`. Implementa o protocolo mínimo de
[RESEARCH_HYPOTHESES.md](RESEARCH_HYPOTHESES.md) como código versionado. Todo resultado é uma
**associação sob o desenho declarado**: o motor não alega causalidade (`claim` fixo) e não
aprova estratégia.

| Módulo | Conteúdo |
| --- | --- |
| `contracts.py` | `HypothesisProtocol` (pré-registro), `FrozenProtocol` (hash + `frozen_at`), `StudyEvent`, vocabulário fechado de exclusões |
| `series.py` | `SeriesView` (janelas O(1) sobre candles finais, lacuna = sem estatística), `measure` (desfecho), `Covariates` (sessão, volatilidade, volume) |
| `stats.py` | médias por cluster, bootstrap estacionário, p-valor bootstrap centrado, p-valor de permutação, Holm e Benjamini-Hochberg |
| `engine.py` | `estimate` (desenvolvimento, holdout, placebos, sensibilidade), `conclude` (correção da família e veredito), `reproduces` |
| `studies.py` | protocolos EH-03, EH-05 e SES-01, adaptadores de evidência e calendário, contrato de extensão da F8 |

## Protocolo pré-registrado

Declarado antes do holdout e congelado por hash: hipótese e nula, direção, desfecho primário e
definição, universo, critérios de inclusão e exclusão, janelas de estimação e de evento,
benchmark (`matched_controls` ou `estimation_mean`), covariáveis de controle, família de testes
com correção, limiares de decisão (`alpha`, `min_effect`, `min_clusters`), bootstrap (confiança,
reamostras, bloco, seed), placebos, horizontes de sensibilidade, desenvolvimento, embargo e
holdout. O contrato recusa: holdout antes de desenvolvimento mais embargo, placebos que não
alcançam `alpha` (`min_placebos ≥ 1/alpha − 1`), protocolo sem placebo ou sensibilidade,
membro fora da família, floats e campos extras.

`freeze` grava o hash e o instante. Eventos do holdout observáveis antes de `frozen_at` saem da
amostra (`pre_freeze`): não são fora da amostra.

## Amostra e controles

- **Disponibilidade:** a janela de desfecho abre em `max(event_time, known_at)` arredondado para a
  grade; a de estimação e o desfecho só valem se os candles estavam disponíveis (tolerância
  `outcome_delay`). Nunca se mede desde a hora de um evento que só se conheceu depois.
- **Sobreposição:** por série, o próximo evento precisa estar a pelo menos
  `horizonte + intervalo + estimação` do anterior; senão sai como `overlap`.
- **Exclusões:** todo evento que sai da amostra recebe um código do vocabulário fechado
  (`EXCLUSIONS`), por período; nada é descartado em silêncio.
- **Controles pareados:** janelas sem evento da mesma série e do mesmo período, a mais de
  `guard` de qualquer evento, com as mesmas covariáveis (sessão UTC, tipo de dia, tercil de volatilidade,
  tercil de volume). Os tercis são ajustados **só no desenvolvimento**, por série. Faltando
  `min_controls`, o evento sai (`no_matched_controls`).
- **Orientação:** para movimentos com direção (reversão, continuação) o desfecho é
  `orientação × (retorno − média dos controles)`.
- **Survivorship e seleção:** o universo é declarado no protocolo; eventos de chaves fora dele
  saem como `unknown_key`; as exclusões ficam visíveis no relatório.

## Estimação

Desfecho anormal por evento → média por cluster temporal (`cluster_span`, grade UTC; vários
ativos no mesmo bucket valem um) → efeito = média dos clusters, intervalo por bootstrap
estacionário (dependência serial), p-valor bootstrap dos valores centrados. Placebos repetem
o desenho com eventos deslocados em dias inteiros (mesma hora do dia) e fora de qualquer
evento real; o p-valor é de permutação com soma de 1 (nunca zero). A sensibilidade reestima o
holdout com outros horizontes. O desenvolvimento é descritivo (replicação de sinal).

## Veredito

Regra única, fixada no protocolo e aplicada por `decide` depois da correção da família
(Holm ou Benjamini-Hochberg sobre os p-valores do holdout; todos os membros declarados precisam
estar presentes):

- **Apoio:** efeito assinado ≥ `min_effect`; intervalo exclui zero na direção; p ajustado ≤
  `alpha`; placebos suficientes e p de placebo ≤ `alpha`; desenvolvimento com o mesmo sinal;
  sensibilidade com o mesmo sinal.
- **Refutação:** o limite superior assinado do intervalo fica abaixo de `min_effect`
  (bilateral: o intervalo cabe em ±`min_effect`).
- **Inconclusão:** o resto, com os motivos listados (`insufficient_clusters`,
  `insufficient_placebos`, quais condições falharam).

**Grau da evidência:** só `confirmatory` (dados `observed` de fontes qualificadas e freeze
prospectivo) pode apoiar ou refutar. `exploratory` (dados `reconstructed`, fontes
`research_only` ou `retrospective=True`) mostra efeito e `uncapped_verdict`, mas o veredito fica
`inconclusive`. `synthetic` serve só aos testes do motor.

## Estudos iniciais

| Família | Protocolos | Desfecho | Limite declarado |
| --- | --- | --- | --- |
| EH-03 | `funding-extreme`, `open-interest-extreme` | razão de variância 2 h | incidência de squeezes e liquidez precisam de liquidações e book coletados ao vivo (`not_assessable`); USD-M é `research_only` (ADR 0008) |
| EH-05 | `stop-hunt-reversal`, `fair-value-gap-continuation` | retorno orientado 1 h | só estrutura de candles; sequências de book e trades dependem de coleta longa |
| SES-01 | `nyse-open-activity` | razão de variância 1 h | calendário oficial lido em 2026-12-06: estudo retrospectivo |

## Extensão F8

Qualquer hipótese futura (EH-01 mempool/blocos, EH-02 halving, EH-04 macro, EH-06 notícias)
vira estudo emitindo `StudyEvent` com `known_at` honesto (primeira disponibilidade) e séries de
candles; o protocolo, os controles e o veredito são os mesmos. `studies.EXTENSIONS` lista o que
cada uma exige e fica `blocked_until_f8`.

## Limitações

- Efeito de dados retrospectivos (calendário lido depois, backfill) é exploratório por contrato.
- Controles pareados dependem de haver janelas sem evento; exposições quase sempre ligadas
  (FVG a cada hora) não formam contraste e saem como `no_matched_controls`.
- Dependência entre ativos é tratada só por clusters temporais; correlação cruzada além do
  bucket não é modelada.
- O bootstrap é percentil sem correção de viés; o p-valor depende da seed e do bloco declarados.
- SES-01: eventos diários em dia útil quase não deixam controle de dia útil no mesmo bloco de sessão; o contraste é fracamente identificável.
- `min_retained_share` exige que o holdout retenha parte dos eventos atribuídos (padrão 50 %).
- Sem correção para múltiplas famílias; cada família corrige só os seus membros.
