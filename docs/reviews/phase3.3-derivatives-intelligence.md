# F3.3 — Inteligência de derivativos: checkpoint, revisão e smoke

Incremento na `main`, a partir de `8f4482c`. Prompt:
[03.3-derivatives-intelligence.md](../roadmap/prompts/03.3-derivatives-intelligence.md).
Estado: `verified` (ver [Decisão](#decisão)). Este documento não é o gate integrado da Fase 3.

## Escopo entregue

Três módulos novos em `quantcore.intelligence`, sem API, rede ou adaptadores. Todos
publicam o `MarketEvidence` da F3.1 por `classify_windows` (F3.2), com vocabulário
fechado de estados, abstenção `unknown`, validade de dois passos e a nota
`research_only` (ADR 0008), porque toda entrada é USD-M.

- **Janelas** (`derivatives_window.py`).
  - `MetricWindow` põe uma métrica de um instrumento numa grade `start + k·step`.
    Modo `event`: o ponto é a observação com evento a até `tolerance` da grade
    (OI, ratios, velas finais, funding aplicado com jitter de 1 ms). Modo `latest`:
    o valor em vigor na grade, conhecido no corte, com idade ≤ `max_age` (funding e
    preços do stream).
  - Só entram recibos `qualified` com `committed_at ≤ as_of`. Pontos ausentes não são
    imputados; usa-se só a sequência contígua final, como na F3.1/F3.2.
  - Entregas idênticas são deduplicadas (`duplicates`). Valores diferentes para o
    mesmo evento, ou eventos distintos com valores diferentes dentro da tolerância de
    um ponto, tornam a janela `insufficient` (`conflicts`).
  - `LiquidationWindow` agrega force orders por bucket (SELL fecha long, BUY fecha
    short). Bucket fora da cobertura é ausente, nunca zero. `stream_coverage` deriva a
    cobertura do feed de mark price de 1 s, que divide a conexão com o forceOrder:
    eventos com intervalo ≤ `max_gap`, fim recuado pelo atraso de publicação `lag`, e
    `known_at` = commit do recibo que prova a cobertura. O bucket não fica disponível
    antes desse recibo.
  - `has_data` virou propriedade do protocolo `Window` (antes `_has_data` com
    `isinstance` em `flow_window.py`), para aceitar as janelas novas.
- **Posicionamento e OI** (`derivatives_positioning.py`): funding, premium mark/index,
  ratios de posicionamento, divergência preço/OI, extremo relativo, proxy de
  alavancagem e mudanças simultâneas.
- **Estresse** (`derivatives_stress.py`): fragilidade, padrões compatíveis com squeeze e
  cascata, e o contrato de vencimentos.

## Regras operacionais

Limiares são padrões de desenvolvimento, fixados antes de avaliação e publicados em
`parameters`. Nenhum método emite sinal de operação. A invalidação geral é a
reclassificação num corte posterior e o vencimento em `valid_until`.

| Método (v1) | Natureza | Estados | Regra resumida | Limites e alternativas declarados |
| --- | --- | --- | --- | --- |
| `funding-imbalance` | `observed` (aplicado) / `estimated` (anunciado) | `longs_pay_extreme`, `longs_pay_elevated`, `baseline`, `shorts_pay`, `shorts_pay_extreme` | Taxa por intervalo: ≥ 0,001; ≥ 0,0003; < 0; ≤ −0,0005. Publica média, persistência de sinal e posto na janela | Mostra quem paga, não por quê. A taxa anunciada é a estimativa da próxima liquidação. No modo `latest`, a persistência conta pontos da grade |
| `mark-index-premium` | `observed` | `premium`, `discount`, `at_par` | (mark − index)/index em bps, faixa ±5 bps, pareado por instante da grade | Mesmo stream da taxa anunciada: `overlapping_evidence` acusa o par |
| `positioning-ratios` | `observed` | `crowded_long`, `crowded_short`, `balanced`, `populations_diverge` | Fração long de top positions e de todas as contas: ambas ≥ 0,65 (ou ≤ 0,35); diferença ≥ 0,10 | Ratios descrevem uma população publicada, não alavancagem |
| `price-oi-divergence` | `inferred` | quatro quadrantes, `oi_change_only`, `price_change_only`, `quiet` | Variação em 12 passos: preço ≥ 0,3 %, OI ≥ 0,5 % | OI é o líquido de contratos abertos e não identifica o lado. Alternativas: hedge contra spot, basis trade, estoque de market maker |
| `relative-extreme` | `inferred` | `extreme_high`, `high`, `typical`, `low`, `extreme_low` | Posto do nível (ou da variação) entre até 288 valores anteriores, mínimo 48; caudas 0,05/0,20 | Relativo só à própria amostra |
| `leverage-proxy-oi-turnover` | `estimated` | `elevated`, `typical`, `depressed` | Proxy = OI × close / volume em cotação dos últimos 12 candles; posto ≥ 0,8 ou ≤ 0,2 entre até 200 anteriores | Unidade: notional aberto por volume negociado no período. Não é alavancagem de conta; margem, colateral e distribuição de alavancagem não são observados |
| `simultaneous-shift` | `inferred` | `simultaneous_shift`, `isolated_shift`, `no_shift` | Conta métricas distintas cuja variação em 3 passos cai na cauda de 5 % da própria história | Coocorrência, não causa comum |
| `positioning-fragility` | `inferred` | `long_side_fragile`, `short_side_fragile`, `mixed_stretch`, `not_fragile` | OI com posto ≥ 0,8 e ≥ 2 condições do mesmo lado: funding elevado (ou negativo), top positions ≥ 0,60 long (ou ≤ 0,40), preço e OI subindo (ou preço caindo com OI subindo) | Descreve posicionamento caro e concentrado; não prevê squeeze. Condições dos dois lados geram `mixed_stretch` e contradição |
| `squeeze-cascade-pattern` | `hypothesis` | `long/short_squeeze_compatible`, `long/short_cascade_compatible`, `deleveraging_without_crowding`, `pattern_invalidated`, `no_pattern` | Em 6 passos: preço ≥ 0,5 %, OI ≤ −0,5 % e funding no início indicando aglomeração do lado espremido. Cascata: ≥ 1 % e OI ≤ −1 %, com liquidações do mesmo lado observadas em ≥ 2 buckets cobertos e ≥ 70 % do volume executado | Confirmação: as quatro pernas (`legs_confirmed/legs_total`). Invalidação: OI subindo no movimento (`no_pattern`) ou liquidações dominadas pelo outro lado (`pattern_invalidated`). Sem cobertura de liquidação, cascata não é confirmável e isso entra em `contradictions`. Sempre "compatível", nunca prova causal |
| `expiry-dated-futures`, `expiry-options` (v0) | — | só `unknown` | Contrato presente, sempre `unavailable` | Ver [Vencimentos](#vencimentos-e-outras-venues) |

Eventos observados (funding aplicado, premium, ratios, liquidações da F3.2) ficam
separados dos estimados (funding anunciado, proxy de alavancagem), dos inferidos e
das hipóteses pelo campo `nature`.

## Cobertura do prompt 03.3

| Item | Situação | Onde |
| --- | --- | --- |
| OI, funding, mark/index, posicionamento e liquidações elegíveis | Atendido, com entradas qualificadas e visíveis no corte | `derivatives_window.py` |
| Basis | Parcial: premium mark/index. O basis perp/spot da F2.4 (`derivatives_basis.py`) não alimenta regra nesta fase (N8) | — |
| Fragilidade, funding, divergência preço/OI, extremos, mudanças simultâneas | Atendido | `derivatives_positioning.py`, `derivatives_stress.py` |
| Squeeze long/short e cascata com confirmação, invalidação e alternativas | Atendido, como `hypothesis` | `derivatives_stress.py` |
| Amostra e cobertura | Atendido: contagens de pontos e histórico, cobertura de liquidação, nota de amostragem do forceOrder | medições e `contradictions` |
| Alavancagem só por proxy declarado | Atendido | `leverage-proxy-oi-turnover` |
| Vencimentos com fonte qualificada, sem misturar com perpétuos | Contrato `unavailable` e plano | abaixo |
| Testes: contraditórios, feed silencioso, amostral, ausentes, alinhamento, duplicação, robustez, explicação | Atendido em `tests/test_intelligence_derivatives.py` (50 testes) | — |
| Hipóteses EH-03 para F5 | Preparado | [EH-03](#preparação-eh-03-para-a-f5) |

## Vencimentos e outras venues

Nenhuma fonte de futuros datados ou opções está qualificada. As candidatas são os
contratos de entrega da Binance (COIN-M e USD-M trimestrais) e as opções da Deribit,
OKX e Bybit. Integrar exige qualificar termos, quotas e relógio por dataset, adaptador
com testes e cadastro de instrumento com data de vencimento. Isso cabe na 03.4
(segunda venue) ou num incremento próprio, decidido pelo Product Owner. Até lá,
`expiry_evidence` sempre se abstém e nada de perpétuo substitui vencimento.

## Revisão independente

Revisão em sessão separada, por um revisor que não implementou o código, em
2026-12-05. Ela rodou a suíte e escreveu experimentos fora do repositório.

**Bloqueantes, ambos corrigidos**
- **B1** O `available_at` do bucket de liquidação podia ser anterior ao recibo que
  prova a cobertura (look-ahead de alguns segundos). Agora `stream_coverage` devolve
  `known_at` e o bucket usa esse recibo. Há teste para isso.
- **B2** A invalidação declarada no squeeze não mudava o estado. Agora vira
  `pattern_invalidated`, com teste.

**Não bloqueantes corrigidos:** N1 premium pareado por instante; N2 cobertura atrasada
vira perna não coberta, sem derrubar o squeeze; N3 configuração de funding degenerada
rejeitada e força do lado negativo pela escala negativa; N4 margem do posicionamento
considera as duas populações; N5 ambiguidade dentro da tolerância vira conflito; N7
funding anunciado com `nature="estimated"` e explicação própria; N9 nota de amostragem
do forceOrder no squeeze; N10 `min_conditions` inatingível rejeitado; N11 proxy de
alavancagem sem parâmetros sem efeito.

**Não bloqueantes pendentes**
- N6: `metric_window` sem observações levanta erro em vez de `unavailable`, porque a
  identidade do instrumento vem das linhas. O chamador trata.
- N8: basis perp/spot da F2.4 sem regra.
- N12: o walk-forward do smoke reescreve o commit para o evento
  (`assumed_at_period_close`) e usa linhas carregadas no corte final.
- Margens de fragilidade e squeeze cobrem só parte dos limiares.
- Coleta: `futures history` grava como final a vela REST recém-fechada e pode
  conflitar com o kline do stream (achado do smoke). Corrigir na camada de coleta.

## Smoke (research_only, ADR 0008)

Coleta nova no PC do projeto em 2026-12-05, com o CLI de `quantcore.market_data.futures`:

- **Stream** (`.artifacts/phase3.3/usdm.sqlite`, SHA-256
  `d44d455aefbcc30b1d5dadbb7d5a905791a948dfa5f414a785aa03c5da36d5ff`): BTCUSDT e
  ETHUSDT, `--interval 5m --seconds 1200`, de 18:54:27 a 19:14:40 UTC, sem gaps,
  reconexões ou falhas de persistência. Em seguida, histórico REST de 48 h no mesmo
  banco.
- **Histórico só REST** (`.artifacts/phase3.3/usdm-history.sqlite`, SHA-256
  `5cd82f732a56c94de10dd349fdc261a0235cd192971167015efbf0157463e65c`): 48 h de velas,
  OI e ratios 5m e seis funding aplicados por ativo, coletados de 19:19:36 a
  19:20:22 UTC, sem conflitos.

Comando: `./.venv/Scripts/python.exe scripts/smoke_derivatives_intelligence.py --db
.artifacts/phase3.3/usdm-history.sqlite --stream-db .artifacts/phase3.3/usdm.sqlite
--out .artifacts/phase3.3/smoke-derivatives.json`. A saída completa não é versionada.

**Achado de dados.** No banco do stream, 4 velas 5m de BTC e 3 de ETH (18:50 a 19:05)
têm duas variantes finais. O REST consultado segundos após o fechamento devolveu a
vela ainda incompleta (close, volumes e contagem de trades menores). O kline
WebSocket e uma consulta REST posterior coincidem. As janelas detectaram o conflito
e as evidências de preço/OI, proxy, squeeze, fragilidade e mudanças simultâneas se
abstiveram como `insufficient`. Por isso o smoke de 5m usa o banco só REST. A causa
fica registrada como pendência da coleta (o histórico REST não deveria gravar como
final uma vela recém-fechada).

**Alinhamento real.** As fontes publicam o mesmo período com atrasos diferentes: no
corte, a vela de ETH das 19:15 já estava lá e o OI ainda não. A primeira execução se
absteve como `domain`. A correção (`align`) corta as janelas válidas no último
instante comum, e a obsolescência continua avaliada por janela. Teste adicionado.

Corte 5m: 19:20:22.589 UTC (commit do histórico). Último ponto comum: 19:15 UTC.

| | BTCUSDT | ETHUSDT |
| --- | --- | --- |
| Preço/OI (12 passos) | `price_down_oi_down` (−2,01 %, OI −1,47 %) | `price_change_only` (−1,42 %, OI −0,02 %) |
| Extremo do nível de OI (288 anteriores) | `typical` (posto 0,677) | `extreme_low` (posto 0,031) |
| Extremo da variação de OI | `typical` | `typical` |
| Proxy de alavancagem (estimado) | `typical` (4,78; posto 0,615) | `typical` (8,00; posto 0,655) |
| Posicionamento | `crowded_long` (top 0,676; contas 0,744) | `crowded_long` (top 0,669; contas 0,695) |
| Fragilidade | `not_fragile` (1 condição long) | `not_fragile` (1 long, 1 short) |
| Squeeze/cascata (6 passos) | `no_pattern` | `no_pattern` |
| Mudanças simultâneas | `no_shift` | `no_shift` |
| Funding aplicado (8 h) | `baseline` (0,0000657) | `shorts_pay` (−0,0000037) |
| Premium mark/index (1 s, 1.197 pontos até 19:14:31) | `discount` (−5,76 bps; mediana −4,29) | `discount` (−5,85 bps; mediana −2,87) |
| Funding anunciado (estimado) | `baseline` (0,0000922) | `baseline` (0,0000502) |
| Liquidações observadas F3.2 (18:55–19:14) | `long_dominant` (43 ordens, 0,766 long) | `long_dominant` (18 ordens, 0,707 long) |

- Variações de preço e OI conferidas contra recálculo independente em ponto
  flutuante a partir das linhas brutas. O replay das evidências de 5m é determinístico.
- `overlapping_evidence` aponta como dependentes todas as evidências de 5m que
  compartilham velas ou OI, e o par premium/funding anunciado (mesmo stream). Uma fusão
  não pode somá-las como independentes.
- A perna de liquidação do squeeze não ficou coberta no corte de 5m: o stream terminou
  às 19:14:29 (cobertura provada pelo recibo das 19:14:31), então o último bucket coberto
  (19:10) já está obsoleto às 19:20. O padrão de cascata só foi exercitado nos testes
  sintéticos.
- Walk-forward em 288 cortes de 5m, com commit suposto no fechamento
  (`assumed_at_period_close`):
  - BTC: squeeze `short_squeeze_compatible` 4, `deleveraging_without_crowding` 47,
    `no_pattern` 237; fragilidade `mixed_stretch` 3, `not_fragile` 285.
  - ETH: squeeze `short_squeeze_compatible` 13, `deleveraging_without_crowding` 28,
    `no_pattern` 247; fragilidade `long_side_fragile` 1, `mixed_stretch` 16,
    `not_fragile` 271.
  - São contagens descritivas, sem desfecho nem afirmação preditiva.

Nada aqui é confirmatório (ADR 0008).

## Preparação EH-03 para a F5

EH-03: extremos de funding ou de OI antecedem mudanças na incidência de squeezes e na
liquidez. Insumos prontos para o pré-registro na 05.4:

- **Exposições:** `relative-extreme` sobre OI (nível e variação) e funding;
  `positioning-fragility` por lado. Limiares desta fase ficam congelados como
  desenvolvimento e não podem ser reajustados na amostra de teste.
- **Desfechos verificáveis:** `squeeze-cascade-pattern` nos 6 a 12 passos seguintes, a
  incidência de liquidações observadas por bucket coberto e a liquidez da F3.2
  (profundidade e resiliência).
- **Controles:** volatilidade (F3.1), volume, sessão, mesma exposição em janelas sem
  extremo e placebos com tempos deslocados.
- **Limites conhecidos:** forceOrder é amostral; OI histórico 5m tem 30 dias na
  Binance; liquidações só existem durante a coleta por stream; vencimentos indisponíveis;
  USD-M histórico é só pesquisa (ADR 0008).

## Decisão

Gate: Python 3.14.4; Ruff, mypy em 99 arquivos, 835 testes rastreados (875 com utc_*), pip check. Sem bloqueante pendente da revisão
independente; os critérios de aceite do prompt 03.3 estão cumpridos, com as lacunas
declaradas acima (vencimentos sem fonte, basis perp/spot sem regra, perna de
liquidação exercitada só em testes sintéticos). Estado `verified`. Nada aqui é
sinal de operação nem resultado preditivo.
