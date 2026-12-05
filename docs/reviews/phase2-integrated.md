# Fase 2 — relatório e gate integrado

Preparado em 2026-12-05 (America/Sao_Paulo) na branch
`codex/quantitative-feature-engine`. Consolida as auditorias de cada
incremento e aplica o [ADR 0008](../adr/0008-limitacao-utc-usdm.md).
Revisão pelo implementador; não houve revisão independente deste relatório.

## Incrementos

| ID | Entrega | Evidência | Estado |
| --- | --- | --- | --- |
| 2.1 | Contratos, 19 métricas versionadas, janelas incrementais | 320 testes; 110 médias em candles USD-M reais. [Auditoria](phase2.1-quantitative-foundation.md) | verified |
| 2.2 | 44 indicadores em quatro famílias | 406 testes; 524 resultados USD-M em duas cadências. [Auditoria](phase2.2-technical-indicators.md) | verified |
| 2.3 | Fluxo de agressão e microestrutura | 466 testes; 3.528 trades e 379 estados de book. [Auditoria](phase2.3-orderflow.md) | verified |
| 2.4 | OI, funding, basis, long/short, liquidações, relações | 486 testes; 118 pares mark/index e benchmark real. [Auditoria](phase2.4-integrated.md) | verified (USD-M `research_only`) |
| 2.5 | Registry, DAG, snapshots, multi-timeframe, bundles e recibos | Gate de 732 testes no último checkpoint; smokes offline sobre snapshots congelados. [Checkpoint](phase2.5-feature-engine.md) | verified (USD-M `research_only`) |

## Critérios do gate integrado F2

Conforme [GATES](../governance/GATES.md#gates-integrados): fórmulas, paridade,
registry, feature PIT e integração.

- **Fórmulas e referências.** Cada família tem referência independente ou
  cálculo manual registrado nas auditorias acima.
- **Paridade lote/incremental.** Demonstrada para estatísticas, janelas,
  indicadores, OI, funding e ratios. Correlações e funções de lote explícito
  não alegam paridade incremental.
- **Registry e DAG.** Executor pelo catálogo versionado cobre estatísticas,
  normalizações, indicadores, trades, book, OI/funding, long/short,
  liquidações e basis, com detecção de ciclos, versões ausentes, reuso de
  intermediários e isolamento por instrumento verificado em benchmark
  multiativo (BTCUSDT e ETHUSDT).
- **Multi-timeframe.** Agregação OHLCV em calendário UTC, nativo versus
  derivado, rejeição de janelas abertas, lacunas e conflitos conhecidos.
- **Feature PIT.** Corte pós-commit com revisões e conflitos conhecidos.
  Limitações aceitas:
  - USD-M: sem prova UTC de visibilidade histórica (ADR 0008). Leituras
    confirmatórias bloqueadas em código; tudo derivado é `research_only`.
  - Spot: candles bloqueados para consumo confirmatório (F1.6).
  - Liquidações: cobertura amostral; ausência de evento não é ausência de
    liquidação.
  - Completude da origem é declarada pelo chamador, não provada.
- **Nenhum consumidor oculto de dado não elegível.** A API confirmatória
  USD-M levanta `FuturesUTCVisibilityError`; adaptadores exigem
  `purpose="research"` e a CLI exige `--research-only`.

## Pendências que não bloqueiam a F2

- Prova UTC por autoridade RFC 3161 (opcional, ADR 0008).
- Soak prolongado, WAL em runtime corrigido e cobertura REST de trades USD-M
  (pendências operacionais da F1).
- Integração das branches F1.5 a F2.5 na `main`.
- Linux e ARM64 não validados.

## Gate de código

`.\.venv\Scripts\python.exe scripts/check.py` em 2026-12-05, Windows, Python 3.14.4, pytest 9.2.0, HEAD `bce2905` com este relatório no workspace: código de saída 0. Ruff lint e format (338 arquivos), mypy em 83 arquivos, 772 testes aprovados e 0 falhos, pip check e validação estática de 19 perfis e oito skills. A primeira execução falhou no Ruff (SIM112) em `tests/test_utc_timestamp.py`, rascunho não rastreado da prova RFC 3161; após grafar `PROGRAMFILES` o gate foi repetido. A contagem inclui os testes desses rascunhos, fora do escopo aprovado (ADR 0008).

**Resultado:** gate integrado F2 aprovado com as limitações acima. A F2 passa a `verified`; `integrated` exige merge na `main`.

## Consequência para a F3

A F3 pode começar; recomenda-se integrar as branches F1.5–F2.5 na `main` antes. Consumidores da F3 devem
tratar USD-M e candles Spot como `research_only` ou abster-se quando a
decisão exigir disponibilidade confirmatória.
