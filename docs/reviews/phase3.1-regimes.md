# F3.1 — checkpoint, revisão e smoke USD-M

Incremento na `main`: o primeiro recorte foi publicado em `adf0349`/`be4a31f`. As
correções da revisão de 2026-12-05 estão em `6460196`. Estado: `verified` (ver [Decisão](#decisão)). Este documento
não é o gate integrado da Fase 3.

## Escopo entregue

Pacote `quantcore.intelligence`, sem dependência de API, rede ou adaptadores.

- **Contrato de evidência** (`evidence.py`). `MarketEvidence` registra família,
  método e versão, instrumento, mercado, horizonte, corte, disponibilidade,
  validade (`valid_until`), entradas com janela e contagem, parâmetros,
  qualidade, estado, força e margem até o limiar, medições, contradições,
  natureza (`inferred` por padrão), referências e explicação. Evidência
  válida exige estado nomeado, entradas visíveis no corte e validade futura.
  Abstenção (`warm_up`, `insufficient`, `gap`, `stale`, `unavailable`,
  `domain`) tem estado `unknown`, sem força nem validade. Força e margem são
  índices das regras, não probabilidades. `fingerprint()` verifica replay.
  Cada método declara um vocabulário fechado de estados (`Method.states`), e um
  estado fora dele é rejeitado antes da publicação.
- **Segmento visível** (`segment.py`). Só entram barras com
  `available_at <= as_of`; uma barra fechada e ainda não publicada é
  conhecimento ausente. Usa-se apenas a sequência contígua final; lacunas e
  dados vencidos levam à abstenção. Ordem, cadência e fechamento após o corte
  são erro do chamador.
- **Tendência** `trend-adx-efficiency` v1: ADX(14), DI e efficiency ratio de
  Kaufman(20). Tendência exige ADX ≥ 25, ER ≥ 0,30 e DI coerente com a
  variação líquida; range exige ADX ≤ 20 e ER ≤ 0,15; o resto é `transition`.
  Conflitos entre ADX e ER e entre DI e variação líquida ficam explícitos.
- **Momentum** `momentum-rsi-roc` v1: RSI(14) com faixa 45/55 confirmado pelo
  sinal do ROC(12); divergência entre eles vira `transition` com contradição.
- **Volatilidade** `volatility-atr-rank` **v2**: posto médio do ATR%(14) atual
  entre os 100 valores anteriores (mínimo 30), sem incluir o próprio valor
  nem dados futuros. Baixa ≤ 0,20 e alta ≥ 0,80. Novo na v2: o posto de
  `transition_lag` (padrão 5) barras atrás, calculado contra o próprio histórico
  anterior, define a faixa anterior; se a faixa mudou, o estado é `transition`,
  com `previous_rank` medido e as duas faixas na explicação.
- **Níveis, rompimento e divergência** (`regime_levels.py`). Pivô com
  `span` 3 só existe depois que a barra `i + span` está disponível; o atraso
  de confirmação é publicado como medição. Suporte e resistência vêm dos cinco
  pivôs confirmados mais recentes. Rompimento, reteste e falha usam o último
  pivô confirmado e tolerância relativa de 0,1%. Divergência compara os dois
  últimos pivôs confirmados com o RSI nesses pontos.
- **Multi-timeframe** `trend-multi-timeframe` v1: alinhamento exige todos os
  horizontes válidos e não vencidos, com a mesma versão do método de tendência;
  caso contrário abstém ou rejeita. Discordância entre horizontes e
  contradições dos componentes ficam visíveis. É evidência derivada dos
  componentes e não deve ser contada junto com eles.
- **Sensibilidade** (`sensitivity.py`): reclassifica com um parâmetro alterado
  por vez e registra estabilidade; configurações inválidas ficam como `None`.

Os limiares são padrões de desenvolvimento fixados antes de qualquer avaliação
e não foram ajustados a resultados. Nenhum classificador emite estratégia ou
ordem.

## Cobertura do prompt 03.1

Conferência item a item de
[03.1-regimes-trend.md](../roadmap/prompts/03.1-regimes-trend.md) contra a entrega.

| Item do prompt | Situação | Onde |
| --- | --- | --- |
| Contrato versionado: ativo, mercado, horizonte, corte, inputs, método, qualidade, validade, contradições, natureza | Atendido | `evidence.py`, teste de contrato |
| Incerteza no contrato | Atendido como margem até o limiar e relatório de sensibilidade; sem probabilidade, por regra do projeto | `margin`, `sensitivity.py` |
| Tendência/range | Atendido | `regime_trend.py` |
| Volatilidade baixa/alta | Atendido (low/normal/high) | `regime_volatility.py` |
| Transição | Atendido em tendência, momentum e, após a revisão, volatilidade v2 | testes de transição |
| Momentum e força | Atendido (`strength` como índice 0–100) | `regime_trend.py` |
| Multi-timeframe | Atendido (1s/1m no Spot, 1m/5m no USD-M) | `regime_mtf.py` |
| Suportes/resistências só com dados conhecidos; pivôs com confirmação e disponibilidade | Atendido | `confirmed_pivots`, teste de confirmação atrasada |
| Rompimento/reteste | Atendido, inclusive falha, nos dois sentidos | testes de alta e de baixa |
| Divergências por regras mensuráveis | Atendido (baixista e altista) | `_divergence_rule`, teste espelhado |
| Quantis e limiares ajustados só em desenvolvimento | Atendido: padrões fixos, posto causal | configs e smoke |
| Correlação, rotação de capital, dominância | **Escopo bloqueado**: sem fonte e universo elegíveis, como o próprio prompt condiciona | — |
| Não inferir fluxo a partir de preço isolado | Atendido: nenhuma família infere fluxo | — |
| Desconhecido/transição e conflitos explícitos | Atendido | `unknown`, `contradictions` |
| Não emitir estratégia ou ordem | Atendido | — |
| Validar sequências controladas | Atendido | 23 testes `synthetic` |
| Estabilidade de limiares e sensibilidade | Atendido | teste de sensibilidade e smokes |
| Atraso de confirmação | Atendido | teste de pivô e medição `confirmation_delay` |
| Mudança de regime | Atendido após a revisão | teste de alta → transição → baixa e walk-forward dos smokes |
| Falta de dados | Atendido (`unavailable`, `gap`, `stale`, `warm_up`) | testes de segmento e abstenção |
| Referência independente | Atendido: ER, ADX e RSI em ponto flutuante nos dois smokes; cálculos manuais da F2.2 | `smoke_regimes.py` |
| Smokes reais com explicações rastreáveis | Atendido (Spot e USD-M, referência por candle) | seções abaixo |
| Separar descrição de capacidade preditiva | Atendido: nada aqui mede poder preditivo | — |

Critérios de aceite: regimes reproduzíveis (fingerprints idênticos no replay),
critérios e disponibilidade testados, ausência de look-ahead testada, abstenção e
sensibilidade registradas. Todos cumpridos.

## Revisão independente (2026-12-05)

Feita por mim, Claude, numa sessão separada da implementação, sobre
`src/quantcore/intelligence/*` e `tests/test_intelligence_regimes.py`, seguindo o
gate científico e o de revisão. Não houve revisão por especialista humano. As
correções abaixo foram escritas pelo próprio revisor: estão cobertas por testes e
pelo gate, mas não passaram por uma segunda revisão.

Look-ahead conferido sem achado: o segmento só aceita barras publicadas até o
corte, e uma barra que fecha depois do corte é erro do chamador. Pivô só existe
com a barra `i + span` visível. O rompimento é avaliado só depois da barra de
confirmação. O posto de volatilidade usa apenas valores anteriores, e o RSI da
divergência é lido no índice do pivô. A validade (`valid_until`) e o limite de
dado vencido usam o mesmo número de barras, então um segmento não vencido nunca
publica evidência já expirada.

**Bloqueante (corrigido)**

- B1. A volatilidade não tinha estado de transição, que o prompt pede junto com
  baixa/alta. Agora é a v2 com `transition_lag` e `previous_rank`, e há testes de
  transição, de faixa estável e de aquecimento do posto defasado.

**Não bloqueantes corrigidos**

- N1. O contrato aceitava qualquer texto como estado. Agora cada `Method` declara
  seus estados e `classify` rejeita um estado fora do vocabulário, com teste. O
  MTF publica `STATES`.
- N2. O MTF combinava componentes de versões diferentes do método de tendência e
  registrava a versão do código, não a dos componentes. Agora rejeita a mistura
  e registra a versão dos componentes, com teste.
- N3. Testes fracos: o teste de níveis aceitava dois estados, só havia
  rompimento de alta e divergência baixista, não havia teste de mudança de
  regime, e o teste de volatilidade "sem valores futuros" não verificava isso.
  Reforçados e ampliados (19 → 23 testes).

**Não bloqueantes abertos**

- N4. `classify` converte qualquer `ValueError` da regra em abstenção `domain`, o
  que pode mascarar um erro de programação. Sugestão: exceção de domínio própria.
- N5. ADX com semente reiniciada (TR ou DM zero) perto do fim abstém como
  `domain`, e não como `warm_up`.
- N6. ADX, RSI e ATR são recursivos (Wilder) e dependem do início do segmento
  visível. Depois de uma lacuna, ou com o lookback de 200 barras em
  níveis/divergência, o RSI de um mesmo pivô muda conforme a janela desliza. É
  causal e reproduzível por corte, mas não é idêntico entre cortes.
- N7. A marcação de evidência derivada no MTF está só na documentação. Sugestão:
  referência explícita aos componentes antes da F3.6 (fusão), para impedir
  contagem dupla.
- N8. A medição `{horizonte}_direction` vale 0 tanto para `range` quanto para
  `transition`.
- N9. A margem da tendência combina escalas distintas (ADX/100 e ER). É um
  índice, não uma probabilidade.

## Validação

Testes sintéticos em `tests/test_intelligence_regimes.py` (23, marcados
`synthetic`): contrato, vocabulário de estados, visibilidade, lacuna, dado
vencido, abstenção por domínio, sequências controladas de alta, baixa e range,
mudança de regime com transição e atraso, conflitos explícitos, ausência de
look-ahead com barra publicada depois do corte, replay por fingerprint,
volatilidade sem valores futuros e com transição de faixa, atraso de confirmação
de pivô, rompimento, reteste e falha nos dois sentidos, divergência baixista e
altista confirmada só após o pivô, multi-timeframe alinhado, misto, vencido e
com versões diferentes, e sensibilidade.

Gate no Windows, 2026-12-05, Python 3.14.4, `scripts/check.py` depois da
revisão: validação estática ok, Ruff lint ok, Ruff format ok (350 arquivos),
mypy sem erros em 92 arquivos, pytest com 795 testes ok e pip check ok. Os 795
incluem 40 testes de `tests/test_utc_timestamp.py` e `tests/test_utc_window.py`,
não rastreados e fora deste incremento; sem eles, 755 ok. Ruff e mypy também
analisaram esses arquivos não rastreados. O gate anterior, sobre o primeiro
recorte, teve 751 testes rastreados.

### Smoke Spot

`./.venv/Scripts/python.exe scripts/smoke_regimes.py` sobre cópia de
`data/market-soak.sqlite3` (SHA-256 `e166db12b1d57eb90230e0ebb4026c5c83d88b947494d61444c2be49b5c8e42d`),
Spot BTC/USDT e ETH/USDT, 63 candles finais de 1m e 3.629 de 1s por ativo,
corte 2026-11-30 10:08:01 UTC. Candles Spot seguem bloqueados para consumo
confirmatório (gate 1.6). Resultados no corte, iguais antes e depois da revisão:

| Família | BTC/USDT | ETH/USDT |
| --- | --- | --- |
| Tendência 1m | transition (ADX 21,2; ER 0,141) | transition, contradição ADX × ER (ADX 35,1; ER 0,001) |
| Momentum | positive (RSI 65,7) | positive (RSI 57,3) |
| Volatilidade v2 | low (posto 0,104 em 48; low 5 barras antes) | normal (posto 0,375 em 48; normal 5 barras antes) |
| Níveis | between_levels | between_levels |
| Rompimento | no_breakout | no_breakout |
| Divergência | none | none |
| Multi-timeframe 1s/1m | mixed | mixed |

O replay gerou fingerprints idênticos, e ER, ADX e RSI conferiram com referências
independentes em ponto flutuante (tolerância relativa 1e-9). A varredura causal
barra a barra teve 27 abstenções de aquecimento em ambos, e a estabilidade da
tendência sob oito perturbações de limiar foi 0,857 (BTC) e 1 (ETH).

### Smoke USD-M (research_only, ADR 0008)

Fonte: coleta nova de klines 1m via `BinanceFuturesClient.history`
(`python -m quantcore.market_data.futures history --symbol BTCUSDT --symbol
ETHUSDT --dataset ohlcv --hours 5`), em 2026-12-05 às 17:46 UTC, para
`.artifacts/phase3.1-usdm/usdm-1m.sqlite3`. Depois foi exportada com
`read --research-only --as-of 2026-12-05T17:46:28Z` para snapshots JSONL
congelados. Os snapshots auditados da F1.6 têm só 59 candles, menos que os 200
pedidos para o histórico completo do posto. Comando:
`./.venv/Scripts/python.exe scripts/smoke_regimes.py --market usd-m`.

| | BTCUSDT | ETHUSDT |
| --- | --- | --- |
| Snapshot | `BTCUSDT-usdm-1m.jsonl`, SHA-256 `17fa687422da230be2d5dedd451e76d8d736f4d63295de3d77addd39529310c0` | `ETHUSDT-usdm-1m.jsonl`, SHA-256 `0ddcfa25f4803e4cd12c52d716b5f653da98e37274c9c8a6936fbdd7f31d6320` |
| Janela | 12:47–17:46 UTC, 299 candles 1m; 59 de 5m agregados | igual |
| Corte (commit) | 17:46:22.117 UTC | 17:46:23.826 UTC |
| Tendência 1m | uptrend (ADX 36,6; ER 0,379) | uptrend (ADX 47,3; ER 0,459) |
| Tendência 5m | uptrend (ADX 33,0; ER 0,612) | transition (ADX 24,5; ER 0,673) |
| Multi-timeframe 1m/5m | aligned_up | mixed |
| Momentum | positive (RSI 69,9) | positive (RSI 72,9) |
| Volatilidade v2 | high (posto 0,86 em 100; high 5 barras antes) | normal (posto 0,70 em 100; normal 5 barras antes) |
| Níveis | between_levels | above_resistances |
| Rompimento | no_breakout | breakout_up |
| Divergência | none | none |
| Walk-forward (299 cortes) | 27 unknown, 166 transition, 52 uptrend, 50 range, 4 downtrend; 36 mudanças | 27 unknown, 166 transition, 54 uptrend, 44 range, 8 downtrend; 52 mudanças |
| Sensibilidade da tendência | estabilidade 1 (7 admissíveis) | estabilidade 1 (7 admissíveis) |

Replay determinístico e ER, ADX e RSI iguais às referências em ponto flutuante
nos dois ativos. Limite: o histórico REST só é gravado depois da coleta, então
todas as barras ficam conhecidas no mesmo instante. O resultado no corte usa os
horários reais de commit. A varredura walk-forward supõe disponibilidade no
fechamento de cada candle e está rotulada `assumed_at_candle_close`. Nada aqui
é confirmatório nem diz algo sobre capacidade preditiva. As saídas completas
estão em `.artifacts/phase3.1-usdm/smoke-{spot,usdm}.json`, que não são
versionadas.

## Decisão

Os critérios de aceite estão cumpridos e não sobra achado bloqueante. Registro
`verified` para a F3.1, com as ressalvas: não houve revisor humano e os não bloqueantes N4–N9 ficam registrados.
Correlação, rotação e dominância são escopo bloqueado por falta de fonte e
universo elegíveis, como o prompt condiciona, e não impedem o `verified`.

## Pendências

- Não bloqueantes N4–N9.
- Correlação, rotação e dominância bloqueadas até haver fonte e universo elegíveis.
- Persistência das evidências fica para o primeiro consumidor (ADR 0002).
- Amostras mais longas; o USD-M segue `research_only` (ADR 0008).
