# F3.4 — Anomalias e comparação entre venues: checkpoint, revisão e smoke

Incremento na `main`, a partir de `37056d8`. Prompt:
[03.4-anomaly-cross-venue.md](../roadmap/prompts/03.4-anomaly-cross-venue.md).
Estado: ver [Decisão](#decisão). Este documento não é o gate integrado da Fase 3.

## Escopo entregue

- **Segunda venue** (`market_data/okx.py`, [ADR 0009](../adr/0009-segunda-venue-okx.md)):
  adaptador REST de velas Spot da OKX, só leitura, sem credenciais. Resolve o
  instrumento (`live`, base e quote iguais ao símbolo pedido), pagina para trás
  (recentes, depois histórico), valida a grade UTC, rejeita duplicata conflitante,
  trata `50011` como 429 e não expõe corpo de resposta em erros. Final só com
  `confirm == "1"` e fechamento antes do recibo. CLI:
  `python -m quantcore.market_data.okx BTC/USDT 1m --start … --end … --database …`.
- **Anomalias de velas** (`intelligence/anomaly_candles.py`): spike de preço/volume,
  stop hunt candidato e fair value gap (SMC/ICT).
- **Anomalias de fluxo e book** (`intelligence/anomaly_flow.py`): desequilíbrio
  transitório, adição/remoção de profundidade compatível com spoofing/layering e
  trades espelhados compatíveis com wash trading.
- **Cross-venue** (`intelligence/cross_venue.py`): divergência de preço e participação
  de volume entre Binance e OKX Spot.
- **Controles** (`intelligence/anomaly_controls.py`): deduplicação de repetições,
  sessão UTC, taxas por estrato e relatório de detecção para casos rotulados.
- **Pendência herdada da 03.3 corrigida**: `futures history` não grava mais como final
  a vela REST fechada há menos de `KLINE_SETTLEMENT` (60 s). A recuperação de lacunas
  do stream para antes dessas velas e as busca no passe seguinte.

## Regras operacionais

Todos os métodos publicam `MarketEvidence` com vocabulário fechado, abstenção
`unknown` e validade de dois passos. Os limiares são padrões de desenvolvimento,
fixados antes do smoke e publicados em `parameters`. A raridade é sempre relativa a
uma baseline declarada da própria janela: z robusto = (x − mediana) / (1,4826 · MAD).
MAD zero abstém como `domain`, salvo no cross-venue, onde vale o piso `min_bps`.

| Método (v1) | Natureza | Estados | Regra resumida | Alternativas e refutação declaradas |
| --- | --- | --- | --- | --- |
| `price-volume-spike` | `inferred` | `price_spike_up/down`, `volume_spike`, `price_volume_spike_up/down`, `none` | Último retorno com z robusto ≥ 5, ou volume com z ≥ 5, contra as 60 barras anteriores | Notícia ou evento agendado; liquidez baixa no horário; gap ou correção tardia; mudança de instrumento ou tick. Publica `hour_utc` |
| `stop-hunt-candidate` | `hypothesis` | `stop_hunt_up/down_candidate`, `pool_broken_up/down`, `no_probe`, `no_pool` | Pool = ≥ 2 pivôs confirmados (span 3) a até 5 bps entre si. A barra de sondagem perfura o toque extremo do pool em ≥ 2 bps, sem que barra alguma entre o último toque e a sondagem o tenha perfurado. Candidato se a sondagem e as 2 barras seguintes fecham do lado de dentro | Refutação: fechamento além do pool (`pool_broken_*`). Alternativas: volatilidade comum em nível óbvio, book raso, notícia. Perfuração dos dois lados abstém (`domain`) por ambiguidade |
| `smc-fair-value-gap` | `hypothesis` | `bullish/bearish_fvg_open`, `bullish/bearish_fvg_mitigated`, `none` | Gap de 3 barras (mínima da 3ª acima da máxima da 1ª, ou o inverso) ≥ 5 bps. Reporta o gap não preenchido mais recente em 60 barras e a contagem de gaps preenchidos | Um gap é também só reprecificação rápida. Definição operacional única de SMC/ICT |
| `transient-flow-imbalance` | `inferred` | `transient/persistent_buy/sell_imbalance`, `none` | Bucket de choque com delta share ≥ 0,5 e z robusto ≥ 4 contra 30 buckets. Persistente se os 3 buckets seguintes mantêm delta ≥ 0,2 do mesmo lado | Ordem-mãe grande ou rajada de liquidações; reação a notícia ou a outra venue |
| `book-add-cancel-candidate` | `hypothesis` | `bid/ask/two_sided_add_cancel_candidate`, `none` | Profundidade na banda sobe ≥ 3× a mediana das 20 amostras anteriores e volta a ≤ 1,5× em até 10 amostras. Candidato se a agressão contra esse lado nos buckets sobrepostos é ≤ 20 % do adicionado e o mid anda ≤ 5 bps | Feeds públicos mostram variação líquida, não ordens nem cancelamentos. Alternativas: requote de market maker, liquidez fora da banda ou em outra venue. Contar buckets sobrepostos inteiros superestima a execução e favorece `none` |
| `mirror-trade-candidate` | `hypothesis` | `mirror_pattern_candidate`, `none` | Pares consecutivos com mesmo preço e tamanho, agressores opostos, a até 500 ms. Candidato com ≥ 5 pares, ≥ 10 % dos trades e ≥ 2× os pares de controle (mesmo lado) | Trades públicos não têm conta: self-trade não é identificável. Alternativas: algoritmos com lote fixo nos dois lados, iceberg num preço |
| `cross-venue-divergence` | `inferred` | `aligned`, `premium_anomaly`, `discount_anomaly`, `transient_divergence` | d = close OKX / close Binance − 1 (bps) na sequência comum de barras. Anomalia se as 3 últimas barras se desviam da mediana das 60 anteriores em ≥ max(5 · escala, 2 bps), sempre do mesmo lado. Publica `exceeds_cost` contra 20 bps de custo de ida e volta | Fricções de transferência, notícia ou manutenção numa venue, latência de coleta ou correção tardia. Um prêmio estável é normal e não é anomalia |
| `cross-venue-volume-share` | `observed` | `typical`, `shift_to_first`, `shift_to_second` | Participação da 2ª venue no volume base das 5 últimas barras contra a mediana das 60 anteriores, limiar ±0,15 | Venues filtram volume de formas diferentes; participação não é market share |

Nenhum estado atribui fraude, manipulação ou intenção a venue ou participante. Os
padrões de book e fita são só *compatíveis* com spoofing/layering e wash trading.

## Controles e falsos positivos

- **Repetição.** `deduplicate` mantém um evento por sequência de método, venue,
  instrumento e estado, com intervalo mínimo declarado (15 min no smoke). Janelas
  sobrepostas redetectam o mesmo episódio em cortes consecutivos.
- **Horário e regime.** `session_of` usa blocos UTC fixos (ásia 0–8, europa 8–13,
  eua 13–21, tarde 21–24). `event_rates` estratifica eventos e avaliações válidas por
  qualquer chave (sessão ou rótulo de regime da F3.1).
- **Falso positivo.** Sem ground truth de intenção nos dados reais, o projeto mede:
  1. `detection_report` (precisão, recall e taxa de falso positivo) só em casos
     sintéticos rotulados. Abstenções ficam à parte;
  2. `baseline_exceedance_share`: fração da própria baseline que passaria no mesmo
     limiar, uma proxy de falso positivo por série;
  3. taxas de evento deduplicadas por sessão no smoke real.
- **Cross-venue sem fonte.** Venue fora de `QUALIFIED_VENUES` gera `unavailable` com
  "cross-venue evidence blocked, univenue only". Mercados diferentes de Spot, quotes
  ou símbolos diferentes, cortes ou cadências diferentes são erro do chamador.

## Testes

`tests/test_intelligence_anomaly.py` (sintéticos rotulados, marcador `synthetic`):

- estados e baselines de cada método;
- relatório de detecção de spikes em dez casos rotulados mais uma abstenção;
- pools abaixo de um extremo antigo e toques espalhados (caso da revisão);
- alinhamento cross-venue, bloqueio de venue não qualificada, piso com MAD zero;
- deduplicação por venue;
- adaptador OKX com `MockTransport`: flag `confirm`, grade UTC, duplicata
  conflitante, paginação recente → histórico, código `50011` e erro sem corpo.

`tests/test_binance_futures.py`: vela fechada há 10 s fica fora do histórico; com
70 s entra; a recuperação para antes da vela não assentada.

## Revisão independente

2026-12-06, subagente em sessão separada, sem revisor humano.

- **Bloqueante, corrigido.** O stop hunt descartava pools ainda não tomados: o
  filtro de "já tomado" usava o extremo de todas as barras anteriores. Isso eliminava
  pools abaixo de uma máxima antiga e pools com toques espalhados dentro da
  tolerância. Agora o filtro olha só as barras entre o último toque e a sondagem, e a
  perfuração é medida contra o toque extremo. Dois testes novos cobrem os casos.
- **Não bloqueantes corrigidos:**
  - a deduplicação separa venues;
  - o cross-venue exige Spot nos dois lados e o mesmo corte;
  - MAD zero no cross-venue usa o piso `min_bps`;
  - `ArithmeticError` abstém como `domain` em `classify` e `classify_windows`;
  - o add/cancel conta os buckets sobrepostos;
  - as abstenções cross-venue levam o config, a família e as notas de pesquisa;
  - a docstring do FVG foi alinhada ao código;
  - a perfuração dos dois lados foi documentada.
- **Teste de `_common`.** O teste novo de sequência comum cobre a contagem de barras
  comuns.

## Smoke

Coleta nova no PC do projeto em 2026-12-06. Todas as entradas são `research_only`.
Script: `scripts/smoke_anomaly.py --binance … --okx … --micro … --symbol BTC/USDT
--symbol ETH/USDT`. Saída em `.artifacts/phase3.4/smoke-anomaly-2.json` (SHA-256
`42e779705e3f451deb7f9f69a6a5261d8c8c590bbd681d4a4e775c8d5f66aa10`).

**Entradas.**

- Binance Spot, backfill 1m de BTCUSDT e ETHUSDT, dia 2026-12-05 UTC:
  1.440 velas por símbolo, sem gaps nem parciais. `binance-spot.sqlite`, SHA-256
  `e17a3400ab36ed07887d37c44f9e2bc1cfa3002853c18f0a6d2071a810eeafa4`.
- OKX Spot, mesmo dia: 13 páginas e 1.440 velas por símbolo, sem parciais e sem
  aberturas faltando. `okx-spot.sqlite`, SHA-256
  `0e94ec1472c20fb26b52eb62ffa535a1b666c1fe015d4b49a3dac2cb00862f02`.
- Microestrutura Binance Spot, 600 s, depth 100, de 00:57 a 01:08 UTC.
  `micro-spot-2.sqlite`, SHA-256
  `d8e873788a2b9bcc4b73f22ee37e907efe8e71a28c0599074af8e69e3bfd25eb`.
  Desvio do relógio local contra a Binance: +21 a +60 ms, com RTT de 320 a 400 ms.

**Achado operacional.** Uma primeira coleta de microestrutura ocorreu com o
serviço Windows Time parado e o relógio local 6,9 s atrasado. Todos os 80.367
eventos ficaram `inconsistent_order` ou `clock_unqualified`, sem `committed_at`, e
o smoke não leu nenhuma observação. O script agora registra `unavailable` nesse
caso. O usuário sincronizou o relógio e a coleta foi repetida.

**Velas, replay retrospectivo** (1.440 cortes por símbolo, disponibilidade
assumida 2 s após o fechamento). A tabela mostra os eventos depois da deduplicação
de 15 min, com os estados válidos entre parênteses.

| | BTC Binance | BTC OKX | ETH Binance | ETH OKX |
| --- | --- | --- | --- | --- |
| Spike | 20 (43 volume, 9 preço+volume) | 33 (67 volume, 11 preço ± volume) | 29 (51 volume, 9 preço ± volume) | 29 (80 volume, 11 preço ± volume) |
| Stop hunt | 32 (9 candidatos, 34 pools rompidos) | 32 (10 candidatos, 30 rompidos) | 40 (15 candidatos, 37 rompidos) | 39 (11 candidatos, 38 rompidos) |
| FVG | 103 (1.336 com gap não preenchido) | 107 | 99 | 99 |

- **Spike.** `baseline_exceedance_share` mediana igual a 0 nas quatro séries: no
  limiar de 5, nenhuma barra da baseline típica passaria. Volume domina os eventos.
- **Stop hunt.** Abstenção `warm_up` em 119 cortes (lookback de 120). Rompimentos
  superam os candidatos em todas as séries.
- **FVG.** Com limiar de 5 bps em 1m, quase todo corte tem um gap aberto ou mitigado:
  a definição é pouco seletiva nesse timeframe. Isso fica registrado como falso
  positivo provável para a EH-05. O limiar não foi ajustado depois do smoke.

**Cross-venue** (OKX contra Binance, 1.440 cortes):

| | BTC/USDT | ETH/USDT |
| --- | --- | --- |
| \|d\| mediana / p95 / máx. (bps) | 0,64 / 2,27 / 4,34 | 0,79 / 2,86 / 6,60 |
| Estados válidos | 1.363 `aligned`, 15 `transient_divergence` | 1.373 `aligned`, 5 `transient_divergence` |
| Eventos após dedup | 4 | 2 |
| Volume share (eventos) | 19 (82 `shift_to_second`, 13 `shift_to_first`) | 13 (50 / 16) |

Nenhuma anomalia persistente de prêmio ou desconto e nenhuma divergência acima dos
20 bps de custo. A divergência da última barra válida bate com uma referência float
independente. O corte "como coletado" (00:32 UTC, recibos reais) saiu `stale`, como
esperado para um backfill de dia fechado (última vela às 00:00). O replay desse corte
deu o mesmo fingerprint.

**Microestrutura** (14 janelas de 3 min por símbolo, cortes 8 s após o fim):
`transient-flow-imbalance`, `mirror-trade-candidate` e `book-add-cancel-candidate` se
abstiveram em 100 % dos cortes (`gap` ou `stale`), sem nenhum evento. Causa medida no
banco: das 115.285 linhas, 39.627 são `clock_unqualified` (RTT de 320 a 400 ms contra
a Binance) e ficam fora da seleção qualificada. Isso abre lacunas de IDs de trade e de
amostras de book. A abstenção é o comportamento correto. As taxas reais desses três
padrões ficam pendentes de uma coleta com relógio qualificado; o limiar de
qualificação não foi relaxado. Resultado inconclusivo, válido pelo critério do prompt.

## Limitações

- OKX e Binance Spot são `research_only` (ADR 0008/0009 e gate 1.6). Sem prova UTC de
  visibilidade.
- O replay retrospectivo de velas assume disponibilidade 2 s após o fechamento,
  porque o backfill foi coletado depois. Só o corte "como coletado" usa recibos reais.
- Padrões de book e fita não identificam participantes nem ordens; resultado
  inconclusivo é válido.
- Os limiares não foram otimizados; nenhum valor preditivo é alegado.

## EH-05

Preparação para a F5 registrada em
[RESEARCH_HYPOTHESES](../RESEARCH_HYPOTHESES.md): eventos = estados candidatos
deduplicados de `stop-hunt-candidate`, `smc-fair-value-gap`, `transient-flow-imbalance`
e `book-add-cancel-candidate` (a F3.2 já tem `liquidity-sweep-candidate`). Desfecho:
retorno e volatilidade nas N barras seguintes, comparados com cortes de volatilidade
e sessão semelhantes sem evento. Refutação: efeito indistinguível dos controles, ou
desaparecimento sob mudança de limiar dentro da faixa de sensibilidade.

## Decisão

`verified` com escopo parcial explícito, em 2026-12-06:

- **verificados:**
  - adaptador OKX;
  - spike, stop hunt e FVG;
  - cross-venue de preço e volume;
  - controles;
  - correção da vela REST;
  todos com testes sintéticos rotulados, revisão sem bloqueante pendente, gate no
  Windows e smoke real;
- **implementados, só com validação sintética e abstenção real:** desequilíbrio
  transitório, add/cancel e trades espelhados. Ficam pendentes as taxas reais numa
  coleta com relógio qualificado.

Gate no Windows em 2026-12-06: Python 3.14.4; Ruff; mypy em 104 arquivos; 891 testes
(851 rastreados mais 40 dos `utc_*` não rastreados); pip check.
