# Estado da execução — QUANT CORE

Atualizado em 2026-12-05 (America/Sao_Paulo).

- **Autorização** Fases 2 a 9 em sequência, dentro dos limites do
  [ADR 0007](../adr/0007-governanca-e-execucao.md).
- **Baseline Git** `codex/market-microstructure` em `452a0f2` e `main` em
  `aa36d77` antes da migração. Ambos os hashes confirmados no origin.
- **Gate da migração** `scripts/check.py` no venv do Windows, Python 3.14.4.
  Ruff lint e formato, mypy, 196 testes, pip check e validação estática de 19
  perfis e oito skills aprovados. [Auditoria](../reviews/manager-pack-migration.md)
- **Branch atual** `codex/quantitative-feature-engine`, a partir da F2.4
  em `0c55d83`, confirmada no origin.
- **Checkpoint de continuidade** Protocolo do [AGENTS.md](../../AGENTS.md#inicialização-e-continuidade)
  validado com uma simulação de retomada a partir de `e8eb2df` e um pedido
  pontual restrito à documentação. Conferidos os dez passos e 54 referências
  e âncoras locais. O gate completo passou com 320 testes, Ruff, mypy,
  pip check e validação estática de 19 perfis e oito skills.
- **Decisão 2026-12-05** O Product Owner aceitou a ausência de prova UTC
  USD-M como limitação documentada ([ADR 0008](../adr/0008-limitacao-utc-usdm.md)).
  O bloqueio confirmatório em código permanece e não impede o gate F2.
- **Gate integrado F2** Aprovado em 2026-12-05: 772 testes, Ruff, mypy em 83 arquivos, pip check e harness. [Relatório](../reviews/phase2-integrated.md)
- **Próxima ação** Integrar as branches F1.5–F2.5 na `main` e então iniciar a F3.1.
  **Histórico da ação anterior** Qualificar fonte UTC verificável ficou
  opcional no backlog.
  Price basis foi validado com 118 pares reais sob capturas conjuntas.
  As leituras confirmatórias USD-M estão bloqueadas por padrão. Long/short e liquidações foram
  reproduzidos em sete bundles a partir de recibos reais.
  A qualificação UTC e a identidade da origem seguem pendentes.
  [Checkpoint](../reviews/phase2.5-feature-engine.md)
- **Limitação PIT USD-M (aceita, ADR 0008)** Auditoria reproduziu publicação de certificado após
  o timestamp que ele registra. Não usar replays históricos desse certificado
  como prova de visibilidade até uma solução e validação causal; também afeta
  as evidências históricas da F2.4. [Achado](../reviews/phase2.5-feature-engine.md#achado-causal-em-revisão)
- **Catálogo de derivativos** Gate com 483 testes e smokes repetidos.
  [Auditoria](../reviews/phase2.4-registry.md)
- **Replay quantitativo** Paridade de OI, funding e ratios demonstrada em
  fixtures. Gate completo com 486 testes. [Auditoria](../reviews/phase2.4-registry.md)
- **Basis Spot/Futures** Smoke comparou 40 candles BTC em snapshot congelado
  sem conflitos. Gate com 481 testes. [Evidência](../reviews/phase2.4-market-smoke.md)
- **Liquidações** Concentração por preço e estatísticas de janelas amostrais
  passaram em gate com 482 testes. Falta validação de todas as relações e
  auditoria integrada da F2.4.
- **Smoke USD-M** 118 pares mark/index e duas liquidações BTC. Gate com
  480 testes. [Evidência e benchmark](../reviews/phase2.4-market-smoke.md)
- **Recorte basis/ratios/liquidações** Gate com 478 testes. Seis médias
  de ratios conferidas em amostras reais. [Auditoria](../reviews/phase2.4-basis-ratios-liquidations.md)
- **Pareamento e correlação** Gate com 473 testes. Métodos testados com
  fixtures sintéticas. [Auditoria](../reviews/phase2.4-alignment.md)
- **Funding e OI** Gate com 470 testes e comparação independente de seis
  estatísticas por ativo na amostra real. [Auditoria](../reviews/phase2.4-funding.md)
- **Gate 2.3** 466 testes e smoke com 3.528 trades e 379 estados de book.
  Uma primeira execução concorrente teve timeout e a execução isolada e o
  gate serial passaram. [Auditoria](../reviews/phase2.3-orderflow.md)
- **Recorte 2.3 de agressão** Gate com 421 testes. Smoke de 3.528 trades
  observados em Spot e USD‑M. Revisão independente confirmou disponibilidade
  de enriquecimentos e quarentena no corte. [Validação](../reviews/phase2.3-trade-flow.md)
- **Entrada 2.3** Correção do conflito retroativo para trades e trades agregados.
  Gate com 413 testes. Reproduzidos 379 estados de book em quatro séries.
  [Auditoria](../reviews/phase2.3-market-data-entry.md)
- **Gate 2.2** 44 indicadores em quatro famílias. Gate completo com 406 testes
  e smoke de 524 resultados USD‑M em duas cadências. [Auditoria](../reviews/phase2.2-technical-indicators.md)
- **Gate 1.6** Verificado para transição restrita. Confirmados 68 candles
  legados fora de ordem e 118 candles USD‑M elegíveis no smoke. Os candles
  Spot ficaram bloqueados para consumo confirmatório. O bloqueio de trades
  foi tratado na entrada da F2.3. [Auditoria 1.6](../reviews/phase1.6-market-data.md)
- **Gate 2.1** Python 3.14.4 no Windows, 320 testes, Ruff lint e formato,
  mypy, pip check e validação estática do harness aprovados. 110 médias
  verificadas em snapshots reais e benchmark sintético registrado.
  [Auditoria](../reviews/phase2.1-quantitative-foundation.md)
- **Pendências conhecidas** WAL em runtime corrigido, soak prolongado,
  cobertura REST recente de trades USD‑M e gaps observados. O checkpoint da
  [F1.5](BASELINE-F1.5.md) preserva os resultados e limites.

| ID | Estado | Git | Gate e evidência | Pendência |
| --- | --- | --- | --- | --- |
| 00.0–01.4 | integrated | `main` em `aa36d77` no baseline | [Histórico](../PROJECT_STATUS.md) | Limites registrados no histórico |
| 01.5 | verified | `452a0f2` no origin | [Checkpoint](BASELINE-F1.5.md) | Integração com main pendente após auditoria causal |
| Gerência | verified | `ab46708` no origin | [Auditoria](../reviews/manager-pack-migration.md) | Pasta original apta para remoção |
| 01.6 | verified (transição restrita) | `ccd756a` no origin | [Auditoria](../reviews/phase1.6-market-data.md) | Consumo confirmatório limitado a USD‑M final qualificado |
| 02.1 | verified | `codex/quantitative-foundation` | [Auditoria](../reviews/phase2.1-quantitative-foundation.md) | Dependente da branch de microestrutura |
| 02.2 | verified | `codex/technical-indicators` | [Gate e catálogo](../reviews/phase2.2-technical-indicators.md) | Branch dependente da F2.1 |
| 02.3 | verified | `codex/orderflow-microstructure-metrics` | [Gate integrado](../reviews/phase2.3-orderflow.md) | Cobertura amostral e limites registrados |
| 02.4 | verified (PIT histórico sob revisão) | `codex/derivatives-quantitative-metrics` | [Gate integrado](../reviews/phase2.4-integrated.md) | Corrida do certificado USD-M sob revisão; integração com main pendente |
| 02.5 | verified (USD-M `research_only`, ADR 0008) | `codex/quantitative-feature-engine` | [Checkpoint](../reviews/phase2.5-feature-engine.md) · [Relatório F2](../reviews/phase2-integrated.md) | Integração com main pendente; PIT USD-M aceito como limitação (ADR 0008) |
| 03.1–09.4 | planned | — | [Índice](../roadmap/INCREMENTOS.md) | Dependências e gates por incremento |
