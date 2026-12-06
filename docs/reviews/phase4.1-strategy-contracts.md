# F4.1 — Strategy Engine, contratos e catálogo inicial: checkpoint, revisão e smoke

Incremento na `main`, a partir de `c693e0d`. Prompt:
[04.1-strategy-contracts.md](../roadmap/prompts/04.1-strategy-contracts.md).
Especificação: [STRATEGIES.md](../STRATEGIES.md). Estado: ver [Decisão](#decisão).

## Escopo entregue

Pacote `src/quantcore/strategy` (não importa API, adaptadores ou rede):

- `contracts.py`: `StrategyDecision` v1 com status `signal`/`no_signal`/`abstained`,
  condições, reason codes de vocabulário fechado, entradas rastreáveis (janela de
  barras, referências, evidências com fingerprint, avaliação da fusão),
  disponibilidade, validade, invalidação, referências simuladas (`SimulatedReferences`
  com risco estimado e razão alvo/stop) e `decision_id` por hash de conteúdo. O
  `parameters_fingerprint` é recalculado na validação.
- `engine.py`: avaliação point-in-time comum (seleção de barras visíveis, evidência
  mais recente da mesma série e do mesmo passo, evidência defasada rejeitada, fusão
  atual do mesmo ativo, mercado e horizonte), contexto Decimal fixo e abstenção com
  motivo.
- `rules.py`: composição `all_of`/`any_of` de checks nomeados.
- `catalog.py`: `trend-following@1`, `breakout@1`, `mean-reversion@1`, `momentum@1`
  e `standard_evidence` (evidências F3.1 a partir das barras visíveis).
- `registry.py`: registro único por (nome, versão), ordem por prioridade, fingerprint.
- `conflicts.py`: política `1` (`abstain` ou `priority`), sem média de direções.
- `cycle.py`: ciclo imutável e idempotente (aberto, duplicado, repetido, revertido,
  expirado, invalidado por barra da mesma série).

Nada aprova tamanho, envia ordem ou otimiza parâmetros. Os padrões são de
desenvolvimento, escolhidos antes de qualquer avaliação.

## Testes

`tests/test_strategy_engine.py`: 29 testes sintéticos (`pytest.mark.synthetic`).
Cobrem as quatro estratégias nos dois lados, fronteiras de referências e validade,
confirmação oposta, breakout fresco, velho, falho, sem rompimento, fechamento aquém do
nível e retest; warm-up, gap, stale, indisponível; evidência ausente, de outra venue,
vencida, abstida, defasada, versão não aceita e versões conflitantes; ATR zero e
referências inválidas; barra futura rejeitada e evidência ou fusão futura ignoradas;
mesma entrada em qualquer ordem e com republicação; parâmetros (fingerprint, validação,
float rejeitado, tipo de configuração); fusão (bloqueio de risco, conflito de direção,
expirada, outro mercado, ativo e horizonte) e um relatório real de `fuse`;
invariantes do contrato; vocabulários; composição; registry; conflitos; ciclo
(duplicado, repetido, expirado, revertido, mantido, ignorado, invalidado, outra série,
ordem entre chaves).

## Revisão independente

Subagente separado (2026-12-06), sem revisor humano, com reprodução própria. Dois
bloqueantes, ambos corrigidos com teste:

- **B1 (corrigido)** Evidência de breakout publicada numa barra anterior, ainda
  válida, era lida como se descrevesse a última barra. Após uma falha, saía sinal long
  com idade 0 e entrada abaixo do nível. Agora evidência cuja janela não termina na
  última barra visível dá `evidence_stale:<método>/lagged`, e o breakout exige
  fechamento além do nível (`breakout_not_beyond_level`, extensão com sinal).
- **B2 (corrigido)** `SignalCycle.observe` invalidava sinais de qualquer série. Agora
  recebe a `SeriesId` e compara com a série das barras do sinal.

Não bloqueantes:

- Corrigidos: expiração dentro de `apply` restrita à chave (N1); fusão exige o ativo
  do contexto e o mesmo horizonte (N3); evidência sem entradas não é selecionada (N4);
  `ValidationError` não vira abstenção (N5); score de trend-following só soma o momentum
  que concorda com o lado (N6); `retest_not_accepted` (N7); fingerprint de parâmetros
  validado no contrato (N8).
- Registrados: sinal repetido não renova validade nem referências (política v1,
  documentada no ciclo); `Decimal("2")` e `Decimal("2.0")` geram fingerprints
  diferentes (parâmetros textuais); trend-following não exige momentum sem
  contradições e momentum não exige tendência sem contradições.

## Smoke

`scripts/smoke_strategies.py`, pesquisa e simulação, sobre o banco da F3.5
(`.artifacts/phase3.5/spot.sqlite`, sha256 `84ba90eb…` nesta leitura; a F3.6 registrou
`8a20fdf3…`, então o arquivo mudou desde então, sem mudança de contagem: 17.568 velas
5m por símbolo). Binance Spot 5m, BTC/USDT e ETH/USDT, 2026-10-05 a 2026-12-05.
Visibilidade assumida no fechamento + 2 s (backfill). Velas Spot seguem bloqueadas para
uso confirmatório (gate 1.6). Janela de 200 barras visíveis por corte.

**Cortes de hora em hora** (2.896 = 1.448 por símbolo; saída
`.artifacts/phase4.1/smoke-strategies.json`, sha256 `b8db5839…`):

| Estratégia | signal | no_signal | Principais motivos de no_signal |
| --- | --- | --- | --- |
| breakout | 116 | 2.780 | no_breakout 2.280, retest_not_accepted 310, breakout_not_fresh 161, failed_breakout 29 |
| trend-following | 529 | 2.367 | regime_mismatch 2.367, evidence_contradiction 458 |
| mean-reversion | 12 | 2.884 | inside_bands 2.667, regime_mismatch 2.300 |
| momentum | 1.707 | 1.189 | regime_mismatch 1.189, evidence_contradiction 115 |

- Nenhuma abstenção sem fusão: os cortes tinham barras e evidências válidas.
- Com a avaliação da Market Fusion v1 de cada corte, os 2.364 sinais viraram
  `fusion_risk_block`: a v1 abstém com `risk_limit:quality` nesse banco (F3.6). O motor
  respeita o bloqueio em vez de contorná-lo.
- Conflitos: 1.730 consensos, 1.154 sem sinais e 12 direções opostas (`abstain`),
  resolvidas por prioridade no modo `priority`.
- Ciclo: 2.364 abertos, 2.298 expirados, 64 invalidados por toque no stop, 9.220
  ignorados. Sem repetição, porque a validade (2 barras pela evidência) é menor que a
  cadência de 1 h.
- Replay com evidência posterior e ordem invertida: 2.896 de 2.896 idênticos.
  Reaplicação no ciclo: 11.584 de 11.584 `duplicate` sem mudança.
- Toque das referências em 12 barras, só descritivo e para registrar falsos positivos
  (não é validação; alvo a 1,5× a distância do stop):
  - breakout: stop primeiro 42, alvo primeiro 34, nenhum 40;
  - trend-following: 184, 146, 198;
  - mean-reversion: 8, 3, 1;
  - momentum: 610, 393, 702.

  Não há evidência de eficácia. Momentum sinaliza em 59 % dos cortes e é pouco seletivo.
- Benchmark (Windows, Python 3.14.4): avaliar as quatro estratégias levou p50 2,3 ms,
  p95 3,6 ms e p99 3,8 ms por corte, sem contar a construção das evidências.


### Cortes a cada 5 min

34.730 cortes (17.365 por símbolo; saída `.artifacts/phase4.1/smoke-strategies-5m.json`,
sha256 `40997f80…`). Exercita o ciclo com repetição:

- sinais: breakout 2.280, trend-following 6.269, mean-reversion 331, momentum 21.064;
  todos viram `fusion_risk_block` com a fusão v1;
- conflitos: 21.206 consensos, 13.197 sem sinais, 327 opostos;
- ciclo: 17.192 abertos, 12.752 repetidos, 12 revertidos, 4.142 mantidos, 16.893
  expirados, 285 invalidados; replay 34.730 de 34.730 e reaplicação 138.920 de 138.920;
- toque em 12 barras (stop primeiro / alvo primeiro / nenhum): breakout 911/520/846,
  trend-following 2.214/1.409/2.627, mean-reversion 125/127/79, momentum
  7.766/4.462/8.806. Cortes vizinhos se sobrepõem, então as contagens não são
  independentes. Não há evidência de eficácia;
- avaliação p50 2,3 ms, p95 3,4 ms, p99 3,9 ms por corte.

## Gate

`python scripts/check.py` no venv do Windows (Python 3.14.4), 2026-12-06: validação
de 19 perfis e oito skills, Ruff lint e formato, mypy em 119 arquivos, 968 testes
(928 rastreados, sem os `utc_*` não commitados) e pip check, todos com saída 0.
Registro em `.artifacts/phase4.1/check.log`.

## Limitações e pendências

- A evidência ainda não tem `known_at` (B4 da F3.6, para a 05.1). A seleção vale para
  stores append-only por `as_of`.
- O motor pinga método e versão, não os parâmetros da evidência. Duas variantes no
  mesmo `as_of` dão `evidence_conflicting_versions`.
- Com a fusão v1 abstendo em dados de uma venue, nenhum sinal sobrevive quando a
  fusão é fornecida. A coleta simultânea de trades, book e velas (pendência da 03.6)
  é pré-requisito para o filtro de fusão ter efeito útil.
- Referências simuladas usam o último fechamento e ATR; custos, slippage e
  preenchimento são da F5.
- Os resultados de toque são descritivos, sem desenho causal; a F5 decide.

## Decisão

F4.1 `verified` para pesquisa e simulação: critérios do prompt cumpridos, revisão
independente sem bloqueante aberto, gate e smoke registrados. Próximo: 04.2.
