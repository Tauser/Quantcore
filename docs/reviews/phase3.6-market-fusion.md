# F3.6 — Market Fusion inicial (MI-09): checkpoint, revisão e smoke

Incremento na `main`, a partir de `8a5d80c`. Prompt:
[03.6-market-fusion.md](../roadmap/prompts/03.6-market-fusion.md). Especificação:
[MARKET_FUSION.md](../MARKET_FUSION.md). Estado: ver [Decisão](#decisão). O gate
integrado da Fase 3 está no [relatório F3](phase3-integrated.md).

## Escopo entregue

- **Regras versionadas** (`intelligence/fusion_rules.py`, `RULES_VERSION = "1"`):
  cada método e versão publicados na F3.1–F3.5 tem uma regra que cobre exatamente o
  seu vocabulário de estados (verificado na importação e em teste). A regra diz o fator
  econômico e o papel:
  - **direção** (voto em `[-1, 1]` ou `None` = observado sem leitura direcional):
    `price_trend` (tendência, multi-timeframe, momentum, rompimento), `price_reversal`
    (divergência RSI), `order_flow` (pressão, spot/futures, acumulação) e
    `book_imbalance` (profundidade);
  - **risco** em quatro dimensões (`market`, `liquidity`, `event`, `quality`) com
    níveis `low`, `elevated` e `high`: volatilidade, derivativos, liquidações,
    anomalias, resiliência, sweep, cross-venue, atividade de sessão;
  - **contexto** (níveis, premium, preço×OI, absorção, FVG, participação de volume);
  - **contrato de ausência** (fluxos externos e vencimentos, sempre ausentes).

  Derivativos, anomalias e cross-venue não votam direção na v1: a F3 não tem
  evidência fora da amostra para o sinal desses efeitos (a F5 decide). O
  `rules_fingerprint` (hash da tabela) vai em todo relatório.
- **Motor** (`intelligence/fusion.py`): `FusionRequest` fixa corte, universo
  (ativo → nomes de instrumento), rótulo de mercado, horizonte, metodologia,
  eventos agendados, cobertura do calendário e, opcionalmente, os mercados lidos.
  `fuse` publica um `FusionReport` com `AssetAssessment` por ativo:
  - índice direcional ordinal em `[-100, 100]`, cobertura, conflito, incerteza,
    fatores favoráveis, desfavoráveis e neutros, cenários `up`/`down`/`flat` (suporte
    em pesos que soma 100, não probabilidade), regimes, riscos com motivos,
    fragilidade, contradições, ausências, validade, condições de invalidação,
    motivos de abstenção, evidências e referências usadas e descartes com motivo;
  - ranking só entre ativos elegíveis com o mesmo horizonte e cobertura comparável
    (`not_comparable` fora da tolerância);
  - `methodology_fingerprint`, `rules_fingerprint` e `fingerprint()` do relatório.
- **Metodologia** `FusionMethodology` versionada (padrões da v1): pesos iguais
  por fator, participação máxima por fator 0,5, no mínimo 2 fatores com leitura,
  cobertura mínima 0,5, tolerância de cobertura 0,25, conflito material a partir de
  0,5, razão de horizonte 12, bloqueio a partir de risco `high`, janela de evento
  30 min antes e depois, no mínimo 2 populações de observação independentes.
- **Dependência e sensibilidade** (`intelligence/fusion_dependence.py`):
  correlação de Pearson dos escores por fator em painel (cortes × ativos), medida
  no desenvolvimento e repetida no holdout, com `dependent` e `stable`;
  `fusion_sensitivity` refaz a fusão por mudança de um parâmetro e registra ranking
  e status. A v1 registra a dependência e não repondera sozinha.

## Regras de seleção e abstenção

1. Visibilidade: só entra evidência com `as_of` até o corte. Republicação exata
   (mesmo fingerprint) e recomputações posteriores não ficam nem registradas.
2. Atribuição por nome de instrumento (`+` junta instrumentos de evidência
   combinada); fora do universo ou dos mercados pedidos → `unassigned`.
3. Método sem regra → `unmapped_method`. Horizonte fora de `[h/12, 12h]` →
   `horizon_incomparable`.
4. Versões: identidade = família, método, versão, instrumento, mercado, horizonte e
   parâmetros; séries de venues diferentes são paralelas. Vale a mais recente até o
   corte (`superseded` para as outras). Uma abstenção sem entradas concorre com as
   séries de todas as venues. Duas versões diferentes no mesmo `as_of` →
   `conflicting_versions` e abstenção.
5. Evidência vencida → `stale` (listada em `missing`); abstenção da fonte → `missing`
   com a qualidade.
6. Dentro de um fator, evidências que consumiram a mesma população de observações em
   tempo sobreposto (`overlapping_evidence`) formam um cluster. Variantes de parâmetro
   do mesmo método contam uma vez dentro do cluster, e cada cluster dá um voto.
7. Abstenção, com todos os motivos: `insufficient_coverage`, `stale_input:<fator>`,
   `no_directional_signal`, `factor_concentration`, `single_observation_population`,
   `material_conflict`, `conflicting_versions`, `risk_limit:<dimensão>`; e
   `coverage_not_comparable` no ranking.

Escores são índices ordinais da metodologia declarada, nunca probabilidades. Nenhuma
avaliação é sinal de estratégia: não há ordem, lado operacional nem tamanho. O
ranking ordena por |índice| (altistas e baixistas juntos), risco e incerteza.

## Testes

`tests/test_intelligence_fusion.py`: 23 testes sintéticos (`pytest.mark.synthetic`).
Cobrem:

- regras × vocabulário de cada motor;
- ranking com cenários ordinais;
- republicação exata, ordem de entrada e replay;
- proxies correlacionados (mesmo voto, voto oposto, venue independente) e variantes
  de parâmetro contando uma vez;
- revisão posterior que não muda o corte histórico, e versão superada;
- contradição material;
- vencido e ausente explícitos, com contratos de ausência;
- versões conflitantes;
- limites de risco, fragilidade e cross-venue;
- eventos agendados com `known_at` e cobertura do calendário;
- ranking com cobertura comparável;
- horizonte, universo, mapeamento e evidência combinada spot+futures;
- uma única população de observação;
- concentração por fator e validação da metodologia;
- sensibilidade de parâmetros;
- dependência desenvolvimento × holdout;
- abstenção nova sem entradas;
- venues paralelas;
- contexto Decimal global;
- fator sem leitura e filtro de mercados.

## Revisão independente

Subagente em sessão separada (2026-12-06), sem revisor humano, com reprodução
própria. Quatro bloqueantes:

- **B1 (corrigido)** A identidade incluía as séries de entrada. Uma abstenção nova com
  `inputs=()`, ou uma leitura `spot_only` depois de `aligned_buy`, não substituía a
  versão antiga, que continuava votando. Agora a identidade ignora as entradas, venues
  diferentes são séries paralelas e uma abstenção sem entradas concorre com todas.
  Testes: abstenção sem entradas, venues paralelas.
- **B2 (corrigido)** Variantes de parâmetro do mesmo método dominavam o cluster pela
  contagem (índice de 38,9 para 71,2 com oito variantes). Agora a média é tirada por
  método antes do cluster. Teste: variantes contam uma vez.
- **B3 (corrigido)** Parte da aritmética rodava no contexto Decimal do chamador, e o
  fingerprint mudava com `prec=6`. Agora toda a fusão roda em contexto fixo. Teste:
  contexto global.
- **B4 (limitado e documentado)** O contrato de evidência não tem tempo de
  conhecimento. Uma reemissão diferente para um `as_of` antigo não é distinguível:
  - com a mesma identidade, vira `conflicting_versions` e abstenção (falha visível);
  - com parâmetros ou versão de método novos, entraria como evidência adicional.

  A garantia vale para stores append-only por `as_of`, e a docstring de `fuse` diz
  isso. Um `known_at` no contrato fica para a 05.1 (replay causal).

Não bloqueantes:

- Corrigidos:
  - mercados filtráveis (`markets`);
  - cobertura medida só sobre fatores com leitura direcional (sem leitura vai a
    `missing` como `:no_reading`);
  - `methodology_fingerprint`;
  - chave de painel com mercado e horizonte, com erro se duplicada;
  - estabilidade `None` sem ponto admissível;
  - limite por população de observação (`single_observation_population`).
- Registrados:
  - calendário ausente não leva à abstenção: risco de evento fica `unknown`, e evento
    agendado é `elevated`, não bloqueia;
  - união transitiva de clusters (uma evidência-ponte junta populações);
  - ranking por |índice| sem separar o lado;
  - sem embargo entre desenvolvimento e holdout;
  - squeeze/cascata compatível como `high` com base em hipótese ainda sem validação
    (bloqueou 96 avaliações no smoke);
  - motores que gravam notas de limitação (research_only, gate 1.6, ADR 0009) em
    `contradictions`, o que polui a lista de contradições.

## Smoke

`scripts/smoke_fusion.py`, research_only, sobre bancos reais já auditados.

**60 dias Binance Spot 5m** (`.artifacts/phase3.5/spot.sqlite`, sha256 `8a20fdf3…`):
BTC e ETH, 17.568 velas cada, de 2026-10-05 a 2026-12-05. 269 cortes a cada 4 h, de
2026-10-21 a 2026-12-04, com 36 evidências por corte. Visibilidade assumida no
fechamento + 2 s (backfill). Os calendários só foram conhecidos em 2026-12-06, então
`event_calendar:not_covered` aparece em todos os cortes.

- v1: 538 de 538 avaliações em abstenção. Motivos:
  - `single_observation_population` 527 (toda direção vem das mesmas velas);
  - `insufficient_coverage` e `risk_limit:quality` 452;
  - `factor_concentration` 441;
  - `risk_limit:market` 96;
  - `material_conflict` 41;
  - `no_directional_signal` 11.

  Ausentes em todos os cortes: `order_flow`, `book_imbalance`, fluxos externos e
  vencimentos. Este é o resultado esperado: preço de uma venue só não sustenta
  ranking.
- What-if `1-whatif-single-population` (`min_independent_sources=1`), fora da v1:
  37 ranqueados. Rankings: ETH 17, BTC 6, ETH>BTC 4, BTC>ETH 3.
- Sinal × retorno seguinte, só descritivo e para registrar falsos positivos (não é
  validação), nos ranqueados do what-if:
  - em 1 h, 14 concordam e 23 são falsos positivos;
  - em 4 h, 21 concordam e 16 são falsos positivos.

  Nas abstenções v1 com índice não nulo, em 1 h, 179 concordam e 195 são falsos
  positivos. Não há evidência de eficácia preditiva.
- Dependência `price_reversal` × `price_trend`: −0,417 no desenvolvimento (n=36) e
  −0,155 no holdout (n=50); não dependente, estável pelo critério.
- Sensibilidade em 13 cortes com 10 perturbações: estabilidade 1,000 em todos. Com
  tudo em abstenção na v1, nenhuma mudança isolada vira o resultado.
- Replay, ordem, republicação e versão posterior: invariantes em todos os cortes.
- Benchmark (container Linux, Python 3.14.6): construir as evidências levou p50
  0,55 s, p95 0,62 s e p99 0,70 s por corte; a fusão levou p50 11 ms, p95 13 ms,
  p99 18 ms e máx. 31 ms. Pico de tracemalloc de 63 MiB.

**1 dia Binance × OKX 1m + USD-M** (`.artifacts/phase3.4/{binance,okx}-spot.sqlite`,
`.artifacts/phase3.3/usdm-history.sqlite`, 2026-12-05): 28 cortes a cada 30 min, das
10:00 às 23:30 UTC.

- v1: 56 de 56 em abstenção (`single_observation_population` 55).
- What-if: 5 ranqueados.
- Risco de mercado `elevated` 32 vezes e `high` 10 vezes (derivativos e volatilidade).
- Os derivativos vencem depois das 19:15, fim do banco, e aparecem como `stale` e
  `missing`.

**Reexecução no PC** (Windows, Python 3.14.4, mesmos bancos em `.artifacts/`): saída
em `.artifacts/phase3.6/smoke-fusion.json` (sha256 `6217478b…`). Deu os mesmos
status: 538/538 e 56/56 em abstenção.

## Limitações

- A v1 nunca ranqueou dado real: falta fluxo de trades e book na mesma janela longa
  das velas. Ranking e comparabilidade só foram exercitados em testes sintéticos e no
  what-if.
- Contrato de evidência sem `known_at` (B4). Calendários sem versão point-in-time
  antes de 2026-12-06.
- Fatores de direção definidos por desenho, não por estimativa; pesos iguais.
  Dependência medida num único par de fatores.
- Sem embargo dev/holdout. Smoke com 2 ativos.
- Herdados: microestrutura sem taxas reais, FVG pouco seletivo em 1m, Londres sem
  horário oficial, USD-M `research_only` (ADR 0008), Spot bloqueado para consumo
  confirmatório (gate 1.6).

## Decisão

Gate no Windows em 2026-12-06 (`scripts/check.py`, Python 3.14.4):

- Ruff check e format ok (386 arquivos);
- mypy sem erros em 111 arquivos;
- 939 testes passaram, ou 899 sem os `utc_*` não rastreados (876 + 23 novos);
- pip check ok.

A revisão independente não deixa bloqueante pendente: B1–B3 foram corrigidos com
teste, e B4 foi restrito e documentado como limite do contrato. A 03.6 fica
`verified`, com a limitação explícita de que a v1 não ranqueou dado real.
