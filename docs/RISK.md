# Risk Engine (F4.3)

Pacote `quantcore.risk`. A Strategy Engine produz uma intenção hipotética
(`StrategyDecision` com `status="signal"`). O Risk Engine decide se ela é admissível
sob uma política versionada e dimensiona a posição a partir de um orçamento de risco.
Ele também informa a exposição simulada depois da decisão. Nada aqui cria, roteia ou
simula a execução de ordens (F5/F7). Nenhum default é perfil financeiro pessoal ou
recomendação de capital real.

## Módulos

| Módulo | Conteúdo |
| --- | --- |
| `contracts.py` | `RiskPolicy` v1 (com fingerprint), `InstrumentSpec`, `Position`, `Portfolio`, `Mark`, `BookState`, `Volatility`, `CorrelationReading`, `MarketSnapshot` |
| `breaker.py` | `BreakerState` serializável e transições puras: `trip`, `record_failure`, `record_success`, `reset`, `advance_recovery` |
| `decision.py` | `RiskDecision` v1: resultado, motivos de vocabulário fechado, `Sizing`, `LimitCheck`, `Exposure` e `decision_id` por hash |
| `engine.py` | `RiskRequest` e `evaluate(request)`, função pura e fail-closed |

## Resultados

| Resultado | Quando | Motivos |
| --- | --- | --- |
| `approve` | o tamanho pedido pelo orçamento cabe em todos os limites | `within_limits` |
| `reduce` | um limite declarado corta o tamanho, e o resto ainda atende o mínimo do instrumento | `reduced:<limite>` |
| `reject` | a intenção é avaliável, mas a política a recusa | `breaker_tripped`, `drawdown_limit`, `equity_nonpositive`, `strategy_conflict`, `fusion_blocked`, `short_not_permitted`, `opposes_open_position`, `volatility_limit`, `book_fragile:<spread\|depth>`, `invalid_references`, `invalidated_by_mark`, `entry_far_from_mark`, `reward_to_risk`, `limit_exhausted:<limite>`, `below_minimum` |
| `abstain` | entradas ou estado inutilizáveis | `intent_not_signal`, `intent_expired`, `input_not_visible`, `state_stale`, `instrument_unspecified:<k>`, `mark_missing/stale:<k>`, `book_missing/stale:<k>`, `volatility_missing/stale:<k>`, `correlation_missing:<k>` |

`approve` e `reduce` exigem tamanho positivo, todos os limites aprovados, exposição
pós-decisão e breaker não disparado. `reject` e `abstain` não têm quantidade aprovada
nem exposição. Uma abstenção não avalia limites.

## Ordem de avaliação

1. Visibilidade do estado: breaker, carteira e snapshot com instante após o corte
   levam a `input_not_visible`, sem contar falha. Carteira ou snapshot mais velhos que
   `max_input_age` levam a `state_stale`.
2. Intenção: precisa ser `signal`, visível e válida (`valid_until > as_of`).
3. Conflito: uma `Resolution` em `conflict` rejeita. Uma resolução de outra série, ou
   que selecionou outra decisão, levanta erro do chamador.
4. Market Fusion: uma abstenção registrada na intenção rejeita (`fusion_blocked`).
5. Breaker: se estiver `tripped`, rejeita qualquer intenção, inclusive com score 100.
6. Spec e mark de cada instrumento envolvido (posições e candidato): ausentes, do
   futuro ou observados há mais de `max_input_age` levam à abstenção. A idade conta
   desde `observed_at`, não desde a publicação.
7. Equity e drawdown: equity ≤ 0 ou drawdown ≥ `max_drawdown` rejeitam e disparam o
   breaker.
8. Volatilidade no horizonte da intenção: ausente ou em outro horizonte abstém; acima
   de `max_volatility` rejeita.
9. Book (se `require_book`): ausente ou velho abstém; spread acima do limite ou
   profundidade zero rejeitam.
10. Direção: short só com liquidação `margin` e `allow_short`; posição oposta aberta
    no instrumento rejeita (sem netting nem virada na v1).
11. Correlação com cada posição aberta: leitura ausente, ou com janela terminada há
    mais de `max_input_age`, conta a posição inteira em qualquer sentido
    (`assume_one`) ou abstém (`abstain`).
12. Mark contra as referências: mark além do stop ou do alvo rejeita
    (`invalidated_by_mark`); entrada a mais de `max_entry_deviation` do mark rejeita
    (`entry_far_from_mark`).
13. Referências arredondadas ao tick e risco/retorno líquido.
14. Tetos de quantidade e arredondamento ao lote.

O score técnico da estratégia nunca é lido. Um teste confirma que score 0 e score 100
dão o mesmo resultado, tamanho, limites e exposição.

## Dimensionamento

- A entrada nunca é melhor que o mark: long usa o maior dos dois, short o menor.
- Arredondamento conservador ao tick. Long: entrada para cima, stop e alvo para baixo.
  Short: entrada para baixo, stop e alvo para cima.
- A exposição da posição nova é medida ao maior valor entre entrada e mark.
- Preenchimento do stop com gap declarado: `stop_fill = stop × (1 ∓ stop_gap_rate)`.
  Stops não garantem execução, e o gap é uma premissa, não uma medida.
- Margem de gap de entrada: o tamanho usa a pior entrada `worst = entrada × (1 ± entry_gap_rate)`
  (long para cima, short para baixo), exposta como `sizing.max_entry_price`. O simulador usa esse
  valor como `price_protection` da ordem a mercado e cancela o fill se a abertura passar dele
  (`price_protection`). Assim a perda não passa do orçamento por gap de entrada; um gap maior
  que a margem deixa a ordem sem fill, e não estoura o risco.
  Limites declarados: o dimensionamento usa a pior entrada também para entradas limit (mais
  conservador que o necessário); no short a proteção limita o fill por baixo, não por cima, então
  um gap para cima não é coberto pelo teto de exposição (o ledger ainda limita caixa e margem);
  mudar o default altera fingerprints e `decision_id`, e os smokes anteriores à 05.4 deixam de
  reproduzir byte a byte.
- Perda por unidade: `|worst − stop_fill| + (worst + stop_fill) × (fee + slippage)`.
- Ganho por unidade: `|alvo − worst| − (worst + alvo) × (fee + slippage)`.
- O risco/retorno líquido (ganho ÷ perda) precisa ser ≥ `min_reward_to_risk`.
- Orçamento: `equity × risk_per_trade`. Quantidade pedida: orçamento ÷ perda por
  unidade, arredondada para baixo ao lote.
- Cada teto obedece a `usado + q × por_unidade ≤ limite × (escala − q × custo)`. Nos
  limites medidos em equity, o custo de entrada reduz a equity (a escala). O teto é
  arredondado para baixo ao lote e recuado um lote enquanto o valor passar do limite. A quantidade aprovada é o menor valor entre o pedido e os tetos.
  Os tetos iguais ao aprovado e menores que o pedido são os limites que vinculam.
- Abaixo de `min_quantity` ou `min_notional`, a decisão é `limit_exhausted:<limite>`
  quando um teto vinculou, ou `below_minimum` quando o próprio orçamento é pequeno.

## Matriz de limites

| Limite | Usado antes | Por unidade | Limite × escala |
| --- | --- | --- | --- |
| `instrument_exposure` | notional da posição no instrumento (ao mark) | max(entrada, mark) | `max_instrument_exposure × equity líquida` |
| `market_exposure` | soma bruta dos notionals na mesma venue e mercado | max(entrada, mark) | `max_market_exposure × equity líquida` |
| `leverage` | exposição bruta de todas as posições | max(entrada, mark) | `max_leverage × equity líquida` |
| `correlated_exposure` | posições no mesmo sentido efetivo com \|ρ\| ≥ limiar, o próprio instrumento e toda posição sem correlação utilizável | max(entrada, mark) | `max_correlated_exposure × equity líquida` |
| `cash` | 0 | ativo: entrada × (1 + custos); margem: entrada × custos | caixa |
| `book_depth` (com book) | 0 | max(entrada, mark) | `max_depth_share × profundidade` |
| `breaker_recovering` (em recuperação) | 0 | perda por unidade | `orçamento × recovery_size_fraction` |

O sentido efetivo de uma posição correlacionada é o sinal da quantidade vezes o sinal
de ρ. Um short num ativo com ρ negativo anda junto com uma intenção long.

## Defaults conservadores de simulação (`simulation-conservative`, v1)

| Parâmetro | Default | Observação |
| --- | --- | --- |
| `risk_per_trade` | 0,25 % da equity | perda potencial com gap e custos |
| `max_instrument_exposure` | 10 % | |
| `max_market_exposure` | 50 % | por venue e mercado |
| `max_leverage` | 1 | bruto ÷ equity: sem alavancagem |
| `max_correlated_exposure` / limiar | 20 % / \|ρ\| ≥ 0,7 | ausente vale 1 |
| `max_volatility` | 5 % no horizonte da intenção | |
| `max_drawdown` / `reset_drawdown` | 10 % / 5 % | disparo e condição de reset |
| `max_consecutive_failures` | 3 | abstenções por entrada indisponível |
| `recovery_decisions` / `recovery_size_fraction` | 5 / 50 % | |
| `fee_rate` / `slippage_rate` / `stop_gap_rate` | 0,10 % / 0,05 % / 0,20 % por lado | premissas, não fills medidos |
| `entry_gap_rate` | 1 % | margem de gap da entrada a mercado; premissa |
| `min_reward_to_risk` | 1 (líquido) | |
| `max_entry_deviation` | 1 % do mark | |
| `max_input_age` | 60 s | marks, book, volatilidade e correlação |
| `require_book` | sim | sem book, abstém |
| `max_spread_rate` / `max_depth_share` | 0,10 % / 10 % | |
| `allow_short` | sim, só com liquidação `margin` | spot nunca vende a descoberto |

A política valida coerência: o reset fica abaixo do limite de drawdown, e
risco ≤ instrumento ≤ mercado ≤ alavancagem.

## Circuit breaker

| De | Para | Gatilho |
| --- | --- | --- |
| `armed` | `tripped` | drawdown ≥ limite, equity ≤ 0, `max_consecutive_failures` abstenções seguidas por entrada indisponível, ou `trip` manual |
| `tripped` | `recovering` | só reset explícito (`engine.reset_breaker`), com motivo do operador e drawdown abaixo de `reset_drawdown` calculado da carteira e de marks frescos, nunca informado pelo chamador |
| `recovering` | `armed` | `recovery_decisions` admissões, com tamanho cortado por `recovery_size_fraction` |
| `recovering` | `tripped` | qualquer gatilho de disparo |

Intenções que não são sinal e intenções expiradas não contam como falha nem como
sucesso. Só uma avaliação com entradas de mercado válidas (marks, volatilidade e book)
zera a contagem. Rejeições anteriores a essas entradas, como conflito, fusão ou
breaker, não zeram. A contagem é global, não por série. O histórico de transições é
validado como cadeia, e só um reset leva a `recovering`. O estado é
serializável e guarda todas as transições. Depois de um reinício, o estado persistido
reproduz as mesmas decisões, e um teste confirma isso pela ida e volta em JSON.

## Limitações

- Sem netting, virada de posição ou liquidação forçada de margem na v1.
- Contagem de falhas global, não por série.
- A `Resolution` não tem venue. Uma resolução de outro instrumento, mercado ou corte,
  ou que não selecionou a intenção, levanta erro do chamador em vez de recusa.
- Exposição de margem medida pelo notional ao mark, sem modelo de margem da venue.
- Volatilidade, correlação e book são entradas: o motor não os estima nem audita.
- Tick, lote e mínimos vêm do `InstrumentSpec` declarado. Nos smokes, são premissas,
  não valores lidos da venue.
- Uma decisão é avaliada isoladamente. Duas intenções no mesmo corte precisam ser
  avaliadas em sequência, com a carteira atualizada pelo chamador.
