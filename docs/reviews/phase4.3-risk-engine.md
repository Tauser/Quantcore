# F4.3 — Risk Engine: checkpoint, revisão, smoke e gate integrado F4

Branch `codex/risk-engine`, a partir de `3b86968` (`main`). Prompt:
[04.3-risk-engine.md](../roadmap/prompts/04.3-risk-engine.md). Especificação e matriz de
políticas: [RISK.md](../RISK.md). Estado: `verified` (ver [Decisão](#decisão)).

## Escopo entregue

Pacote novo `src/quantcore/risk`, sem API, adaptadores ou rede. Ele importa só o
domínio e os contratos da estratégia.

- `contracts.py`: `RiskPolicy` v1 versionada, com fingerprint e coerência validada.
  Também `InstrumentSpec` (tick, lote, mínimos, liquidação `asset`/`margin`),
  `Position`, `Portfolio` hipotético, as entradas `Mark`, `BookState`, `Volatility` e
  `CorrelationReading`, e o `MarketSnapshot`. Fingerprints não dependem da ordem.
- `breaker.py`: `BreakerState` serializável, com histórico validado como cadeia.
  Transições `trip`, `record_failure`, `record_success`, `reset` e
  `advance_recovery`.
- `decision.py`: `RiskDecision` v1 com `approve`/`reduce`/`reject`/`abstain` e motivos
  de vocabulário fechado. Traz `Sizing`, `LimitCheck` por limite, `Exposure`
  pós-decisão simulada, versão e fingerprint da política, identidades das entradas,
  estado do breaker depois da decisão, premissas e `decision_id` por hash.
- `engine.py`: `RiskRequest`, `evaluate` (pura e fail-closed), `current_drawdown` e
  `reset_breaker`, que calcula o drawdown da carteira em vez de recebê-lo.

Defaults `simulation-conservative` fixados antes do smoke: risco de 0,25 % por
intenção, 10 % por instrumento, 50 % por mercado, alavancagem 1, 20 % correlacionado,
drawdown de 10 % e book obrigatório. A tabela completa está em
[RISK.md](../RISK.md#defaults-conservadores-de-simulação-simulation-conservative-v1).
Nenhum parâmetro foi ajustado depois do smoke.

## Testes

`tests/test_risk_engine.py` tem 54 testes sintéticos (`pytest.mark.synthetic`):

- dimensionamento com custos e gap no stop calculado à mão;
- limite exato (valor igual ao limite passa; um lote a mais não);
- redução por instrumento, mercado, correlação, caixa, profundidade e recuperação;
- limite esgotado, abaixo do mínimo e posição existente no mesmo sentido ou oposta;
- arredondamento conservador ao tick e ao lote nos dois sentidos;
- stop arredondado para zero e risco/retorno líquido abaixo do mínimo;
- short só com margem e com a política permitindo;
- correlação ausente, velha, baixa, negativa e política estrita;
- entradas ausentes, velhas, do futuro ou de outro horizonte;
- carteira velha;
- book frágil por spread e por profundidade zero;
- volatilidade acima do limite;
- intenção sem sinal, expirada, em conflito e bloqueada pela fusão;
- drawdown no limite exato e logo abaixo, e equity zero;
- breaker:
  - disparo;
  - rejeição de sinal com score 100;
  - reset recusado e reset válido;
  - recuperação até re-armar;
  - disparo na recuperação;
  - falhas consecutivas;
  - cadeia de histórico inválida;
- reinício pela ida e volta em JSON com decisões idênticas;
- score 0 e 100 com o mesmo resultado;
- contratos recusando float, bool, tamanhos negativos ou zero e política incoerente;
- integração F4: Trend Following real → `resolve` → `evaluate`.

## Revisão independente

Subagente separado (2026-12-08), sem revisor humano. Ele reproduziu os achados com
scripts fora do repositório. Encontrou seis bloqueantes, todos corrigidos com teste:

- **B1** Os limites eram medidos na entrada de referência e ignoravam o mark. Com
  entrada 10 e mark 100, o motor aprovava 45,6 % da equity contra um limite de 10 %.
  Agora a entrada a mais de 1 % do mark rejeita (`entry_far_from_mark`). A entrada
  nunca é melhor que o mark, e a exposição usa o maior valor entre entrada e mark.
- **B2** Uma intenção com mark já além do stop era aprovada. Agora ela é rejeitada
  (`invalidated_by_mark`).
- **B3** A idade era contada desde a publicação. Uma marca de 2 h publicada agora
  passava. Agora conta desde `observed_at`, e a correlação desde `window_end`.
- **B4** O reset aceitava qualquer drawdown informado, inclusive float e valores
  negativos. Agora `reset` exige Decimal em [0, 1], e `reset_breaker` calcula o
  drawdown da carteira com marks frescos.
- **B5** Qualquer rejeição zerava as falhas, então um feed stale intercalado com
  rejeições nunca disparava o breaker. Agora só uma avaliação com entradas de mercado
  válidas zera a contagem.
- **B6** A alavancagem pós-decisão chegava a 1,0015 com limite 1, por causa dos custos.
  Agora os limites medidos em equity usam a equity líquida dos custos de entrada.

Não bloqueantes corrigidos:

- N1: correlação ausente agora conta a posição em qualquer sentido;
- N2: carteira ou snapshot velhos abstêm (`state_stale`);
- N3: o arredondamento do quociente recua um lote se cruzar o limite, e `passed`
  compara o valor com o limite;
- N4: uma admissão exige limites, motivos iguais aos limites vinculantes, perda
  coerente e detalhes fechados;
- N6: o histórico do breaker é validado como cadeia, e só um reset leva a
  `recovering`;
- N7: fingerprints independentes da ordem, e exposição por mercado bruta.

N5 ficou registrado: a `Resolution` não tem venue, e uma resolução incoerente levanta
erro do chamador em vez de recusa. A contagem de falhas é global, não por série.

## Smoke

`scripts/smoke_risk.py` reaproveita o registry e a composição do smoke da F4.2. Só
pesquisa e simulação, sem ordem. Base `.artifacts/phase4.2/spot.sqlite` (sha256
`0657b7b2…`): Binance Spot 5m de BTC, ETH, SOL, BNB e XRP, de 2026-10-05 a 2026-12-05,
com visibilidade assumida no fechamento + 2 s. Cortes horários.

Entradas calculadas das velas visíveis no corte:

- mark: último fechamento 5m;
- volatilidade: desvio de 48 retornos 5m, escalado ao horizonte;
- correlação: Pearson de 200 retornos 5m.

Não há book nesta base. Tick, lote e mínimo de 5 USDT são premissas declaradas, não
lidas da venue. A carteira hipotética começa com 10.000 USDT. Posições fecham no
primeiro corte depois da validade da intenção, ao fechamento visível com custos. Isso
não é simulação de execução e não mede desempenho.

| | política padrão | pesquisa sem book |
| --- | --- | --- |
| cortes | 1.448 | 1.448 |
| intenções selecionadas pela composição | 4.424 | 4.424 |
| resultado | 3 `abstain` (`book_missing`), depois 4.421 `reject` (`breaker_tripped`) | 11 `reduce`, 4.413 `reject` |
| breaker | `armed → tripped` por três falhas seguidas | `armed` até o fim |
| replay (ida e volta em JSON) | 4.424/4.424 idênticos | 4.424/4.424 idênticos |
| `evaluate` p50/p95/p99 | 0,14/0,17/0,23 ms | 0,15/0,20/0,25 ms |

Na pesquisa sem book, as rejeições foram:

- 2.352 `short_not_permitted` (Spot não vende a descoberto);
- 2.059 `reward_to_risk` (líquido abaixo de 1 com custos e gap);
- 2 `volatility_limit`.

As 11 admissões foram reduções: 10 pelo limite por instrumento e 2 pela correlação.
Com stops próximos, o orçamento de 0,25 % pediria mais de 10 % da equity. Nas 11
admissões, alavancagem, instrumento, mercado, valores dos limites, perda dentro do
orçamento e caixa não negativo ficaram dentro dos limites.

Em 2 admissões, uma posição admitida antes passou de 10 % ao mark atual. O motor
limita o que admite, mas não reduz posições existentes (limitação registrada).

O registry do smoke inclui `liquidity-sweep@1` (`hypothesis`), herdado da F4.2. As
17 intenções dele foram rejeitadas. Com a Market Fusion v1, nenhuma intenção chega ao
risco nesta base (smoke da F4.2). Saída: `.artifacts/phase4.3/smoke-risk.json`, sha256
`85523b91…`.

## Gate de código

`python scripts/check.py` no venv do Windows (Python 3.14.4, 2026-12-08):
validação do projeto, Ruff lint e formato (413 arquivos), mypy em 126 arquivos, 1.046
testes (1.006 rastreados mais os 40 `utc_*` não commitados) e pip check. Log em
`.artifacts/phase4.3/check.log`.

## Gate integrado F4

| Critério | Evidência |
| --- | --- |
| Estratégia e risco separados | `quantcore.risk` só consome `StrategyDecision` e `Resolution`; a estratégia não dimensiona nem aprova |
| Limites verificados | `LimitCheck` por limite em toda admissão; testes de limite exato e invariantes no smoke |
| Fail-closed | entradas ausentes, velhas ou do futuro abstêm; o breaker dispara por falhas e drawdown; a política padrão sem book abstém e dispara no smoke real |
| Decisões repetíveis | `decision_id` por hash, replay em JSON idêntico em 4.424 casos e no teste de reinício |
| Nenhuma ordem real | nenhum módulo cria ordem; notas no contrato; execução segue em F5/F7 |
| Critérios e versões registrados | `policy_version`, `policy_fingerprint`, fingerprints de carteira, snapshot e breaker em cada decisão |

## Decisão

F4.3 `verified` na branch `codex/risk-engine`. Gate F4 aprovado para pesquisa e
simulação. Pendências:

- `Resolution` sem venue (N5) e contagem de falhas global;
- sem netting, virada, margem da venue ou redução de posição que ultrapassou o limite
  por deriva;
- book real simultâneo para usar a política padrão em dado real;
- tick e lote lidos da venue em vez de declarados.
