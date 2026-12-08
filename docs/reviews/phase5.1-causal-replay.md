# F5.1 — Backtesting: dataset congelado e replay causal (checkpoint, revisão e smoke)

Branch `codex/causal-replay`, a partir de `4adb27b` (`main`). Prompt:
[05.1-causal-replay.md](../roadmap/prompts/05.1-causal-replay.md). Estado: `verified`
(ver [Decisão](#decisão)). Sem execução financeira; somente pesquisa e simulação.

## Escopo entregue

Pacote novo `src/quantcore/backtest`, sem API, adaptadores de rede ou serviços externos.

- `dataset.py`: `DatasetSpec` (universo, fonte, período, finalidade, modo de
  conhecimento, premissa, cobertura mínima, calendário `crypto-utc-continuous/v1`),
  `ReplayRecord` (barra ou quarentena, com `available_at` no relógio do replay e rótulo
  `observed`/`reconstructed`), `DatasetManifest` (por série: fontes, esperado, presente,
  utilizável, gaps, revisões, quarentenas, exclusões por motivo, primeira e última
  disponibilidade, defasagem máxima e hash dos registros; hash total; recusas) e a
  política de consumo versionada `05.1/v1`.
  - **Observado**: só revisões finais `qualified`, conhecidas no `committed_at` durável.
    Um backfill gravado hoje é observado hoje, nunca na data do candle.
  - **Reconstruído**: última revisão final, conhecida `end_time + delay` sob premissa
    declarada; revisões colapsadas e conflitos sem data são excluídos e contados. Nunca
    é confirmatório.
  - Um dataset tem um único modo, então reconstruído não passa por observado.
  - `verify_dataset` recalcula resumo, hashes, ordem, grade, período, numeração de
    revisões e a premissa do modo reconstruído. `save_dataset`/`read_dataset` congelam
    em `manifest.json` + `records.jsonl`; a leitura exige o hash registrado fora do
    artefato.
  - Recusas: série vazia, cobertura utilizável abaixo do mínimo, reconstruído para uso
    confirmatório e mercados sem qualificação confirmatória (Spot Binance pelo gate 1.6,
    USD-M pelo ADR 0008, OKX pelo ADR 0009, qualquer outro como `market_unqualified`).
- `replay.py`: `Replay` com relógio simulado monotônico, ordem por disponibilidade e
  desempate estável (série, abertura, tipo, revisão). Inclui:
  - `advance_to`, paginação `pages()` que não parte um instante e `ReplayView` presa a
    um instante, que expira quando o relógio anda;
  - `bars` com a última revisão conhecida, sem quarentena; `samples` com o conjunto
    completo de revisões e conflitos para o `FeatureEngine`; `aggregate` só com candles
    maiores completos, ancorados no início do dataset;
  - `checkpoint`/`resume` com hash do estado aplicado; `rng(nome)` determinístico por
    seed. Recusa dataset não verificado, inelegível ou de outra finalidade.
- `consumers.py`: `run_cutoffs` (fingerprint por cutoff e saída), `StrategyStep`
  (evidência calculada nas barras visíveis e carimbada `known_at` = cutoff; recusa
  evidência do futuro), `DecisionPipeline` (Strategy → Risk Engine por sinal) e
  `FeatureStep` (snapshot sobre o conjunto completo de revisões).
- `market_data/sqlite.py`: `revision_history` lê revisões atuais e arquivadas com a
  evidência de commit de cada uma e os conflitos com a hora de escrita. A tabela nova
  `candle_conflict_writes_v1` grava essa hora (relógio injetável, nunca antes da
  disponibilidade declarada). `candle_evidence(as_of=...)` continua uma leitura de
  auditoria: esconde candles com conflito detectado em qualquer momento e ignora
  revisões arquivadas, por isso não serve a replay.
- **B4 da F3.6**: `MarketEvidence.known_at` opcional (≥ `as_of`, fora do fingerprint),
  com `knowledge_time` e `visible_at`. A fusão e a Strategy Engine só leem publicações
  conhecidas até o cutoff. Para o mesmo `as_of`, vence a conhecida por último (a fusão
  registra as anteriores como `revised`); empate com conteúdo diferente continua
  `conflicting_versions`. Evidência sem `known_at` mantém o comportamento v1.

## Testes

39 testes sintéticos novos (`tests/test_backtest_replay.py`,
`tests/test_evidence_known_at.py`):

- timestamp sem fuso, relógio para trás, view expirada, série fora do dataset;
- gap congelado no manifesto e visível no replay;
- evento tardio invisível até o commit;
- conflito descoberto depois sem reescrever o passado, inclusive via store com
  reimportação que declara disponibilidade antiga;
- conflito sem hora de escrita excluído; cobertura utilizável sem quarentena;
- revisão conhecida depois, revisão com commit fora de ordem;
- candle maior incompleto ou com constituinte em quarentena nunca exibido; dia
  ancorado às 07:00;
- checkpoint/resume igual à execução contínua; checkpoint adulterado, de outra
  configuração ou com clock que omite registros recusado;
- paginação sem partir instante; RNG por seed;
- manifesto adulterado, ordem trocada, reconstruído disfarçado de observado, dataset de
  outro hash e deslocamento da premissa recusados;
- recusas de confirmatório, cobertura, série vazia, USD-M e mercado desconhecido;
- Strategy e Risk só com o passado conhecido e determinísticos; evidência do futuro
  recusada; `FeatureStep` vê o conflito;
- `known_at`: validação, fingerprint, reemissão após o cutoff, revisão posterior,
  empate, legado, reversão A→B→A igual na fusão e na estratégia, revisão tardia de
  `as_of` antigo que não desloca o mais novo.

## Revisão independente

Subagente em sessão separada, sem revisor humano, em 2026-12-08, com reprodução de cada
bloqueante. Três bloqueantes, todos corrigidos com teste:

- **B1** O conflito era datado pela disponibilidade declarada da entrega conflitante.
  Uma reimportação tardia colocava a quarentena no passado (look-ahead). Agora vale a
  hora de escrita no store; conflito sem ela exclui o candle (`conflict_untimed`).
- **B2** A deduplicação da fusão mantinha a publicação conhecida primeiro. Em A→B→A a
  fusão usava B e divergia da estratégia. Agora mantém a mais recente.
- **B3** O hash do manifesto era autorreferente: um dataset forjado com hashes
  recalculados era aceito. Agora `read_dataset` exige o hash externo, `Replay` aceita
  `expected_manifest_hash`, e a verificação checa invariantes por modo.

Não bloqueantes corrigidos: N1 (alinhamento pela época quebrava 1w e semanas), N2
(cobertura contava quarentena), N3 (revisão com commit fora de ordem), N6
(documentado e testado). N4 e N5 ficam documentados no módulo: evidência carimbada num
replay reconstruído não deve ir a um store como observada; o checkpoint não restaura
estado de consumidor (breaker, carteira) nem o digest de cutoffs anteriores.

## Smoke

`scripts/smoke_replay.py` sobre cópia de `.artifacts/phase4.2/spot.sqlite`: Binance Spot
5m, cinco símbolos, de 2026-10-05 a 2026-12-05. A saída está em
`.artifacts/phase5.1/smoke-replay.json` (sha256 `21e1844b…`).

- **Observado** (manifesto `aa175e35…`): de 17.568 candles por série, só 8.000 a 11.000
  têm commit qualificado; o resto é `clock_unqualified`. A defasagem máxima é de cerca
  de 62 dias, porque o backfill foi gravado em 2026-12-06. O dataset é recusado por
  cobertura. Com cobertura 0,4, o replay vê 0 barras BTC em 2026-12-05, 7.000 às
  04:27:20 de 2026-12-06 e 11.000 em 2026-12-07. A história não aparece antes de ser
  conhecida.
- **Reconstruído** (manifesto `9506d0d8…`, premissa de 2 s): 87.840 registros, sem
  gaps nem exclusões. O round trip congelar/ler confere, e o uso confirmatório é
  recusado (premissa reconstruída e gate 1.6 nos cinco símbolos).
- **Pipeline**: 336 cutoffs horários (de 2026-11-21 a 2026-12-04) e 6.720 decisões das
  quatro estratégias do catálogo. Paridade exata (status, direção e motivos) com a
  construção direta usada nos smokes F4.2–F4.3, e duas execuções e o checkpoint/resume
  com o mesmo fingerprint (`ad9915f1…`). O Risk Engine abstém nos 1.393 sinais
  (`volatility_missing`), porque o smoke não fornece volatilidade nem book. Sem
  evidência de eficácia.
- **Benchmark** (Windows, Python 3.14.4, uma execução):
  - construção: 23 s (observado) e 26 s (reconstruído); leitura com verificação, 12,6 s;
  - streaming: 18.100 registros/s;
  - pipeline: p50 87 ms, p95 115 ms e p99 128 ms por cutoff (5 símbolos × 4 estratégias);
  - pico rastreado de 1,86 GB pelo `tracemalloc`, que inflaciona o valor. Datasets
    maiores precisam de leitura paginada do store.

## Gate de código

`python scripts/check.py` no venv do Windows (Python 3.14.4) em 2026-12-08. Passaram:
validação do projeto, Ruff lint e formato, mypy em 130 arquivos, pytest com 1.085
testes (1.045 rastreados e 40 dos `utc_*` não rastreados) e pip check.

## Limitações e pendências

- Nenhum dado real atual é elegível para replay observado confirmatório: o Spot está
  bloqueado (gate 1.6), o USD-M é `research_only` (ADR 0008) e o backfill foi
  certificado só em parte, com commit em dezembro.
- O modo reconstruído usa a última revisão do store (vintage de hoje). Revisões
  anteriores não são datadas.
- A hora de escrita de conflitos só existe a partir desta entrega. Conflitos antigos
  excluem o candle no modo observado.
- O `known_at` não entra em `EvidenceRef` nem no `decision_id`, para não mudar os ids
  existentes.
- O dataset é materializado em memória; não há leitura paginada do store.
- O replay cobre só candles. Trades, book, OI e funding ficam para quando o simulador
  (05.2) precisar deles.

## Decisão

Os critérios de aceite foram cumpridos:

- replay determinístico;
- manifesto verificável contra um hash externo;
- testes adversariais de leakage;
- dataset inelegível recusado;
- nenhum histórico reconstruído rotulado como observado.

A revisão não deixou bloqueante pendente. A 05.1 fica `verified` para pesquisa.
