# Estado da execução — QUANT CORE

Atualizado em 2026-12-08 (America/Sao_Paulo).

- **F10 (2026-12-10)** Autorizada pelo [ADR 0012](../adr/0012-painel-web-e-mercado-ao-vivo.md).
  10.1 e 10.2 `implemented`, publicadas na `main` com aprovação. Gate no Windows: 1.420 testes, `npm test` (5)
  e build do painel; smoke real Binance Spot (só contagens) e conferência no navegador. Sem revisão
  independente ainda; o gate F10 é na 10.6.
- **10.3** `implemented`, publicada na `main`: indicadores (43, smoke real em 1m e 1h), desenhos, comparação e
  replay.
- **10.4** `implemented`, publicada na `main`: livro/negócios, derivativos, liquidações, rastreador e alertas; smoke
  real (só contagens).
- **10.5** `implemented`, publicada na `main`: inteligência (regimes, contexto, rede, calendário, macro, notícias),
  paper e laboratório.
- **10.6** `integrated`, publicada na `main`: revisão independente (2 bloqueantes corrigidos) e
  [gate F10](../reviews/phase10-integrated.md). Próximo: nada autorizado além da F10.
- **Autorização** Fases 2 a 9 em sequência, dentro dos limites do
  [ADR 0007](../adr/0007-governanca-e-execucao.md).
- **Baseline Git** `codex/market-microstructure` em `452a0f2` e `main` em
  `aa36d77` antes da migração. Ambos os hashes confirmados no origin.
- **Gate da migração** `scripts/check.py` no venv do Windows, Python 3.14.4.
  Ruff lint e formato, mypy, 196 testes, pip check e validação estática de 19
  perfis e oito skills aprovados. [Auditoria](../reviews/manager-pack-migration.md)
- **Integração F1.5–F2.5** Concluída em 2026-12-05 pelos PRs #2 a #7. A `main`
  está em `4fede53` no origin e o gate na `main` passou com 772 testes.
- **Branch atual** `main`, a partir de `4fede53`, para a F3.1.
- **F3.1 verified** Primeiro recorte implementado: contrato de evidência
  versionado e classificadores de tendência, momentum, volatilidade, níveis,
  rompimento/reteste, divergência e multi-timeframe. Testes sintéticos e smoke
  Spot de pesquisa registrados no [checkpoint](../reviews/phase3.1-regimes.md).
  Gate no Windows aprovado em 2026-12-05 (Python 3.14.4; Ruff, mypy em 92
  arquivos, 751 testes rastreados ok, 791 com os utc_* não rastreados, e pip
  check). Revisão independente em 2026-12-05 (sessão separada, sem revisor
  humano): um bloqueante corrigido (volatilidade sem `transition`, agora v2),
  três não bloqueantes corrigidos e seis registrados (N4–N9). Smoke USD-M
  research_only com 299 klines 1m por ativo e referências float de ER, ADX e
  RSI. Gate pós-revisão: 755 testes rastreados (795 com utc_*). Estado
  `verified`; correções em `6460196`.
- **F3.2 verified** Evidências de fluxo e liquidez em `quantcore.intelligence`
  (`flow_window`, `flow_trades`, `flow_book`, `flow_external`):
  - pressão com persistência e fragilidade, absorção candidata, possível sweep,
    acumulação/distribuição, divergência spot/futures, profundidade visível,
    resiliência pós-choque e liquidações observadas;
  - fluxos de ETF, stablecoins, carteiras e exchanges só como contrato ausente até
    a F8;
  - detector de dupla contagem (`overlapping_evidence`).

  Revisão independente em 2026-12-05 (subagente em sessão separada, sem revisor
  humano): três bloqueantes corrigidos (vencimento, cobertura até o fim da janela,
  documentação); N1–N6 abertos. Gate no Windows em 2026-12-05: Python 3.14.4, mypy
  em 96 arquivos, 785 testes rastreados (825 com os utc_*). Smoke nos snapshots
  auditados da F2.3 e no stream da F2.4, com entradas intactas.
  [Checkpoint](../reviews/phase3.2-smart-money-liquidity.md)
- **F3.3 verified** Evidências de derivativos em `quantcore.intelligence`
  (`derivatives_window`, `derivatives_positioning`, `derivatives_stress`):
  - funding (aplicado observado, anunciado estimado), premium mark/index,
    posicionamento por ratios, divergência preço/OI, extremo relativo, proxy de
    alavancagem declarado, mudanças simultâneas, fragilidade e padrões compatíveis
    com squeeze e cascata (`hypothesis`, com confirmação e invalidação);
  - vencimentos de futuros datados e opções só como contrato `unavailable`.

  Revisão independente em 2026-12-05 (subagente em sessão separada, sem revisor
  humano): dois bloqueantes corrigidos (disponibilidade da cobertura de liquidações;
  invalidação do squeeze) e nove não bloqueantes corrigidos. Smoke com coleta nova
  USD-M (stream 20 min e 48 h REST), research_only. Gate no Windows aprovado em 2026-12-06 (Python 3.14.4; Ruff, mypy em 99 arquivos, 835 testes rastreados, 875 com os utc_*, pip check).
  Achado: `futures history` grava como final a vela REST recém-fechada, que conflita
  com o kline do stream. [Checkpoint](../reviews/phase3.3-derivatives-intelligence.md)
- **F3.4 verified (escopo parcial explícito)** Anomalias e cross-venue em
  `quantcore.intelligence` (`anomaly_candles`, `anomaly_flow`, `anomaly_controls`,
  `cross_venue`) e segunda venue OKX Spot (velas) em `market_data/okx.py`
  ([ADR 0009](../adr/0009-segunda-venue-okx.md), `research_only`):
  - spike preço/volume, stop hunt candidato e FVG (SMC/ICT como `hypothesis`);
  - divergência de preço e participação de volume Binance × OKX, com bloqueio
    `unavailable` para venue não qualificada;
  - desequilíbrio transitório, add/cancel compatível com spoofing/layering e trades
    espelhados compatíveis com wash trading (`hypothesis`, sem atribuir intenção);
  - deduplicação, sessão UTC, taxas por estrato e relatório de detecção rotulado.

  Pendência da 03.3 corrigida: `KLINE_SETTLEMENT` de 60 s no histórico REST USD-M.
  Revisão independente em 2026-12-06 (subagente em sessão separada, sem revisor humano):
  um bloqueante corrigido (stop hunt descartava pools válidos) e oito não bloqueantes
  corrigidos. Gate no Windows em 2026-12-06 (Python 3.14.4; mypy em 104 arquivos; 851
  testes rastreados, 891 com os utc_*; pip check). Smoke com 24 h de velas 1m de
  Binance e OKX: cross-venue com |d| mediano de 0,6 a 0,8 bps e nenhuma anomalia
  persistente. Os três detectores de microestrutura se abstiveram em 100 % da coleta
  real: um terço dos recibos ficou `clock_unqualified` (RTT de 320 a 400 ms). As taxas
  reais desses detectores continuam pendentes.
  [Checkpoint](../reviews/phase3.4-anomaly-cross-venue.md)
- **F3.5 verified** Sessões e eventos em `quantcore.intelligence`:
  - `session_calendar`: fusos IANA do pacote `tzdata` (2026.6, IANA 2026f;
    [ADR 0010](../adr/0010-calendarios-e-fusos.md)), convenções versionadas
    `utc-blocks/v1` e `local-business-hours/v1` (`official=False`), sobreposições e
    fronteiras cripto UTC de dia, semana e mês;
  - `market_calendar` e `market_calendars_data`: NYSE 2026–2028 e TSE 2026–2027
    copiadas das páginas oficiais, com cobertura, versões, `known_at` e eventos
    previstos, conhecidos e ocorridos. A LSE ficou fora por falta de horário oficial;
  - `session_metrics`: estatísticas descritivas por janela, sazonalidade, janelas de
    evento e a evidência `session-activity/v1`.

  Revisão independente em 2026-12-06 (subagente, sem revisor humano): nenhum
  bloqueante; nove não bloqueantes corrigidos e um aberto (verificador de fontes sem
  checar coluna e completude). Gate no Windows em 2026-12-06: Python 3.14.4, mypy em
  108 arquivos, 876 testes rastreados (916 com os utc_*), pip check. Smoke com 60 dias
  de velas Binance Spot 5m de BTC e ETH, cobrindo as duas trocas de DST. Resultados:
  - fronteiras 1d e 1w reais sem divergência;
  - europe+us com o maior volume por hora;
  - abertura NYSE com variância pós/pré de cerca de 4x, mas o placebo no Thanksgiving
    também subiu, então o efeito não é atribuível só à bolsa;
  - 0 de 256 eventos conhecidos point-in-time: os estudos são retrospectivos.

  O relógio do PC estava sem NTP ("Local CMOS Clock") em 2026-12-06.
  [Checkpoint](../reviews/phase3.5-sessions-events.md)
- **F3.6 verified** Market Fusion v1 (MI-09) em `quantcore.intelligence`:
  - `fusion_rules`: regras versionadas para cada método e estado;
  - `fusion`: corte, universo, horizonte e metodologia versionados. Inclui:
    - seleção point-in-time e versões;
    - clusters por população de observação;
    - cobertura, conflito, risco em quatro dimensões e fragilidade;
    - cenários ordinais, invalidação e abstenção com motivos;
    - ranking só com cobertura comparável;
  - `fusion_dependence`: dependência entre desenvolvimento e holdout, e
    sensibilidade.

  A revisão independente (subagente, sem revisor humano, 2026-12-06) achou quatro
  bloqueantes. B1–B3 foram corrigidos com teste. B4 (sem `known_at` no contrato de
  evidência) foi restrito e documentado.

  Gate no Windows em 2026-12-06: Python 3.14.4, mypy em 111 arquivos, 899 testes
  rastreados (939 com os utc_*), pip check. Smoke em 297 cortes reais: v1 em
  abstenção em todos, porque toda direção vem de uma única população de velas. O
  what-if com uma população ranqueou 37. Não há eficácia preditiva.
  [Checkpoint](../reviews/phase3.6-market-fusion.md) ·
  [Relatório integrado F3](../reviews/phase3-integrated.md)
- **F4.1 verified** Strategy Engine em `quantcore.strategy`:
  - contrato `StrategyDecision` v1 (`signal`/`no_signal`/`abstained`, condições,
    reason codes fechados, entradas rastreáveis, validade, invalidação, referências
    simuladas e risco estimado, `decision_id` por hash);
  - avaliação point-in-time comum, registry, composição de regras, conflitos
    (política `1`) e ciclo de sinal idempotente;
  - `trend-following@1`, `breakout@1`, `mean-reversion@1` e `momentum@1`, padrões de
    referência sem claim de eficácia.

  Revisão independente em 2026-12-06 (subagente, sem revisor humano): dois bloqueantes
  corrigidos (evidência defasada lida como atual; ciclo invalidando outra série) e sete
  não bloqueantes corrigidos. Gate no Windows em 2026-12-06: Python 3.14.4, mypy em
  119 arquivos, 928 testes rastreados (968 com os utc_*), pip check. Smoke em 2.896
  cortes horários de Binance Spot 5m (60 dias): 2.364 sinais, replay idêntico, e todos
  bloqueados quando a fusão v1 é fornecida (`risk_limit:quality`). Sem evidência de
  eficácia. [Checkpoint](../reviews/phase4.1-strategy-contracts.md)
- **F4.2 verified** Estratégias complementares e composição em `quantcore.strategy`:
  - contrato `StrategyDecision` v2: natureza da evidência, `peer_inputs`, reason codes
    novos e nota de hipótese obrigatória;
  - `volatility-squeeze@1`, `mtf-confirmation@1`, `divergence@1`, `volume-spike@1` e
    `market-rotation@1` (universo declarado nos parâmetros), de referência;
    `liquidity-sweep@1` como `hypothesis`, fora do registry padrão;
  - hipóteses de manipulação recusadas em qualquer requisito; entradas estrangeiras só
    da mesma origem e sem defasagem;
  - composição v1 congelada (membros, maturidade, política, vigência), uma decisão por
    membro, populações e evidências compartilhadas, sem risco.

  Revisão independente em 2026-12-06 (subagente, sem revisor humano): dois bloqueantes
  corrigidos (universo da rotação fora do fingerprint e escolhível depois; origens
  estrangeiras não qualificadas) e quatro não bloqueantes corrigidos. Gate no Windows em
  2026-12-06: Python 3.14.4, mypy em 121 arquivos, 952 testes rastreados (992 com os
  utc_*), pip check. Smoke em 7.240 cortes horários de cinco símbolos Spot 5m (SOL, BNB
  e XRP baixados em 2026-12-06): replay idêntico, composição reproduzível, 283 cortes com
  direções opostas e consensos sempre de uma população. Com a fusão v1, 1.218 de 7.365
  sinais sobreviveram (na F4.1, nenhum). Sem evidência de eficácia.
  Correção de 2026-12-07 (decisão do usuário): a fusão v1 se abstinha em 100 % dos
  cortes nas duas fases. A evidência de divergência elevou a cobertura a 0,5 e tirou o
  `risk_limit:quality`, mas sobraram `single_observation_population` (e
  `material_conflict` em 690). `_fusion_block` só bloqueava `risk_limit:*`. Agora
  qualquer abstenção bloqueia (`fusion_abstained:<motivo>`). Gate: 992 testes, Ruff,
  mypy, pip check. Smoke repetido: 0 de 7.365 sinais com a fusão, sem fusão idêntico.
  Saída `.artifacts/fusion-gate/smoke-strategies.json`, sha256 `85c03a08…`.
  [Checkpoint](../reviews/phase4.2-strategy-catalog.md)
- **F4.3 verified** Risk Engine em `quantcore.risk` (branch `codex/risk-engine`):
  - `RiskPolicy` v1 versionada (defaults `simulation-conservative`), carteira hipotética,
    marks, book, volatilidade, correlação e specs de instrumento;
  - `RiskDecision` v1 `approve`/`reduce`/`reject`/`abstain`, com limites, motivos,
    versões, fingerprints e exposição pós-decisão simulada;
  - circuit breaker com transições, reset explícito (drawdown calculado da carteira) e
    recuperação com tamanho reduzido.

  Revisão independente em 2026-12-08 (subagente, sem revisor humano): seis bloqueantes
  corrigidos com teste (limites na entrada e não no mark, intenção já invalidada, idade
  por publicação, reset com drawdown do chamador, falhas zeradas por rejeições, alavancagem
  acima do limite pelos custos) e seis não bloqueantes corrigidos. N5 registrado. Gate no
  Windows em 2026-12-08: Python 3.14.4, mypy em 126 arquivos, 1.006 testes rastreados
  (1.046 com os utc_*), pip check. Smoke em 1.448 cortes da base da F4.2 com 4.424
  intenções: a política padrão abstém sem book e dispara o breaker; a de pesquisa sem book
  reduz 11 e rejeita 4.413, com replay idêntico. Gate F4 aprovado para pesquisa.
  [Checkpoint](../reviews/phase4.3-risk-engine.md) · [Matriz](../RISK.md)
- **F5.1 verified** Dataset congelado e replay causal em `quantcore.backtest` (`main` em
  `bb2c3e8`, a partir de `4adb27b`):
  - manifesto verificável com universo, fontes, período, calendário, cobertura
    utilizável, gaps, exclusões e hashes; leitura exige hash externo;
  - modos `observed` (commit qualificado) e `reconstructed` (premissa declarada, nunca
    confirmatório); política de consumo `05.1/v1` (gate 1.6, ADR 0008, ADR 0009);
  - relógio simulado, ordem estável, paginação, view que expira, agregação só de
    candles completos, checkpoint/resume e RNG por seed;
  - consumo Strategy/Risk/Feature; `revision_history` no store com hora de escrita de
    conflitos (`candle_conflict_writes_v1`);
  - B4 da F3.6 resolvido: `known_at` na evidência, usado pela fusão e pela estratégia.

  Revisão independente em 2026-12-08 (subagente, sem revisor humano): três bloqueantes
  corrigidos com teste (conflito datado pela entrega, deduplicação A→B→A na fusão,
  hash autorreferente) e quatro não bloqueantes corrigidos; N4 e N5 documentados. Gate
  no Windows em 2026-12-08: Python 3.14.4, mypy em 130 arquivos, 1.045 testes
  rastreados (1.085 com os utc_*), pip check. Smoke no store da F4.2 (5 símbolos Spot
  5m): o replay observado não vê nada antes do commit de 2026-12-06; o reconstruído (2 s)
  tem paridade exata com a construção direta em 6.720 decisões, repetição e resume com
  o mesmo fingerprint, e o uso confirmatório é recusado.
  [Checkpoint](../reviews/phase5.1-causal-replay.md)
- **F5.2 verified** Simulador de execução, custos e carteira histórica em `quantcore.execution`
  (`main` em `f4ff831`, a partir de `c2a9e5e`):
  - ordens market/limit/stop com latência, cancelamento atrasado, fila desconhecida, fill
    parcial e vela ambígua resolvida contra a carteira, com sensibilidade;
  - ledger idempotente com custo médio, PnL, funding, margem/liquidação modelada e
    `reconcile()`; carteira lida pelo Risk Engine; aprovação de risco obrigatória.

  Revisão independente em 2026-12-08 (subagente, sem revisor humano): três bloqueantes
  corrigidos com teste (cota de aprovação, OCO parcial, teto de caixa com custos) e seis
  não bloqueantes corrigidos. Gate no Windows: Python 3.14.4, mypy em 136 arquivos, 1.137
  testes (1.097 rastreados), pip check. Smoke no dataset reconstruído da F5.1 (336 cortes):
  ledgers reconciliam, execução reproduzível, perdas acima do orçamento em 2 de 10 trades
  a mercado porque a política de risco orça menos custo que o simulador.
  [Checkpoint](../reviews/phase5.2-execution-simulator.md) · [Referência](../EXECUTION.md)
- **F5.3 implementada (sem commit)** `quantcore.performance` e `aligned_risk_policy`; 35 testes novos, gate
  no Windows com 1.172 testes, Ruff, mypy e pip check; revisão independente sem bloqueante. Smoke em
  `.artifacts/phase5.3/`. Pendências: desvio entre preço dimensionado e abertura do fill a mercado,
  margem/liquidação/funding no benchmark. [Checkpoint](../reviews/phase5.3-performance.md)
- **Pendências pré-05.4 (2026-12-08, sem commit)** Desvio de entrada resolvido pela opção C:
  `entry_gap_rate` no dimensionamento e `price_protection` no fill a mercado (ver [RISK](../RISK.md));
  gate 1.176 testes. Smoke repetido: com a margem todos os 1.393 sinais são rejeitados, também no
  diagnóstico R/R 0,5, sem afrouxar pisos. Pendência da F3.3 (vela REST recém-fechada gravada como
  final) já corrigida na F3.4 (`KLINE_SETTLEMENT`). Dados observados só existem desde 2026-12-06:
  limite de tempo de coleta, sem correção de código. `utc_*` seguem fora do git.
- **F5.4 implementada (sem commit)** `quantcore.eventstudy`: protocolo congelado, controles pareados, placebos, correção de família, holdout e veredito com teto exploratório. Revisão independente: quatro bloqueantes corrigidos. Gate no Windows: 1.226 testes. Smoke real (60 dias, 5 símbolos): SES-01 e EH-05 inconclusivos por amostra; EH-03 não avaliável. Gate F5 consolidado. [Checkpoint](../reviews/phase5.4-event-study.md) · [Referência](../EVENT_STUDY.md)
- **F6 verified (integrada na `main`)** `quantcore.optimization` e `quantcore.validation`: busca Grid/Random, walk-forward com purge e embargo, holdout de toque único, robustez, veredito e Model Registry. Revisão independente: quatro bloqueantes corrigidos. Gate no Windows: 1.293 testes. Smoke real com avaliador de brinquedo rejeitado pelo harness. Gate F6 para pesquisa. [Checkpoint](../reviews/phase6-optimization-validation.md) · [Referência](../OPTIMIZATION.md)
- **F7.1 implementada (sem commit)** `quantcore.paper`: motor de paper trading em tempo real, journal atômico, recuperação, guarda fail-closed, feed público em memória (sem gravar dados de mercado, decisão do PO). Revisão: 2 bloqueantes corrigidos. Gate: 1.301 testes. Smoke real de 4 min ok. [Checkpoint](../reviews/phase7.1-paper-engine.md) · [Referência](../PAPER.md)
- **F7.2 implementada (sem commit)** Monitoramento, alertas locais, fleet (uma conta por estratégia), divergência paper x replay e soak configurável. Revisão: 1 bloqueante corrigido. Gate: 1.308 testes. Soak real de 8 min com 2 restarts ok. Gate F7 consolidado. [Checkpoint](../reviews/phase7.2-paper-monitoring.md) · [Gate F7](../reviews/phase7-integrated.md)
- **F8.1 implementada (sem commit)** `quantcore.macro`: FRED/ALFRED com chave fora do Git, store local de vintages, qualificação, leitura point-in-time, surpresa só com consenso anterior (indisponível hoje), calendário de releases e eventos EH-04. Smoke real: 13 de 14 datasets qualificados. [Checkpoint](../reviews/phase8.1-macro-intelligence.md) · [Referência](../MACRO.md)
- **F8.2 implementada (sem commit)** `quantcore.onchain`: cadeia e mempool via mempool.space, reorg e leitura as-of, métricas versionadas, métricas avançadas não qualificadas (sem valores inventados), eventos EH-01/EH-02. [Checkpoint](../reviews/phase8.2-bitcoin-onchain.md) · [Referência](../ONCHAIN.md)
- **F8.3 implementada (sem commit)** `quantcore.news`: fontes oficiais qualificadas, conteúdo externo tratado como dado, dedup com versões, verified_news só com fontes independentes, fluxos não qualificados, eventos EH-06. [Checkpoint](../reviews/phase8.3-news-events.md) · [Referência](../NEWS.md)
- **F8.4 implementada (sem commit)** `quantcore.ai`: relatórios citados e validados, fallback determinístico, provedor offline por padrão, sem autoridade financeira. [Checkpoint](../reviews/phase8.4-ai-intelligence.md) · [Referência](../AI.md)
- **F8.5 implementada (sem commit)** `quantcore.context` (fusão contextual com pesos congelados), EH-04 definido em código e executado com congelamento retroativo (inconclusivo, exploratório), estados de EH-01/02/06, matriz MI-01 a MI-10. [Checkpoint](../reviews/phase8.5-context-studies.md) · [Gate F8](../reviews/phase8-integrated.md) · [Referência](../CONTEXT.md)
- **F9 integrada na `main` (`bc13265`); autorização das fases 2 a 9 encerrada (ADR 0007).** API loopback com token e SSE, segurança, WAL corrigido em SQLite afetado, backup/restore/retenção sem token nem dados de mercado, scripts PowerShell, soak de 1 h em memória, gate F9 e relatório F0–F9. [Gate F9](../reviews/phase9-integrated.md)
- **Checkpoint de continuidade** Protocolo do [AGENTS.md](../../AGENTS.md#inicialização-e-continuidade)
  validado com uma simulação de retomada a partir de `e8eb2df` e um pedido
  pontual restrito à documentação. Conferidos os dez passos e 54 referências
  e âncoras locais. O gate completo passou com 320 testes, Ruff, mypy,
  pip check e validação estática de 19 perfis e oito skills.
- **Decisão 2026-12-05** O Product Owner aceitou a ausência de prova UTC
  USD-M como limitação documentada ([ADR 0008](../adr/0008-limitacao-utc-usdm.md)).
  O bloqueio confirmatório em código permanece e não impede o gate F2.
- **Gate integrado F2** Aprovado em 2026-12-05: 772 testes, Ruff, mypy em 83 arquivos, pip check e harness. [Relatório](../reviews/phase2-integrated.md)
- **Próxima ação** Iniciar a 05.3 (desempenho), após publicar a 05.2. Pendências da 05.2:
  custo da política de risco menor que o do simulador, premissas de tick/lote/taxas
  declaradas e simulação só com candles. Pendências da 05.1: nenhum dado
  real elegível para replay observado confirmatório, reconstruído só com a vintage atual,
  conflitos antigos sem hora de escrita, `known_at` fora do `decision_id`, dataset em
  memória e replay só de candles.
  Pendências da 04.3: `Resolution` sem venue, contagem de falhas global, sem netting
  nem redução de posição que passou do limite por deriva, book real simultâneo e tick/
  lote lidos da venue. Pendências da 04.2:
  - sweep por trades e book, confirmação por derivativos e cross-venue, e rotação por
    fusão, todos dependentes de dados;
  - validação de `liquidity-sweep@1` (F5);
  - vigência da composição só declarada.

  Pendências da 04.1: parâmetros da evidência não
  fixados pela estratégia e sinal repetido sem renovação. Pendências da 03.6:
  - coleta longa simultânea de trades, book e velas para a fusão ter populações
    independentes;
  - embargo entre desenvolvimento e holdout;
  - notas de limitação em `contradictions`;
  - squeeze tratado como `high` sem validação.

  Pendências da 03.5: LSE e outras bolsas sem fonte de horário qualificada, verificador
  de fontes sem checagem de coluna e completude, virada de mês sem conferência com
  dados reais e relógio do PC sem NTP. Pendências da 03.4: taxas reais de transient,
  add/cancel e mirror, e FVG 1m pouco seletivo. Fluxos externos e vencimentos seguem
  para a F8.
  **Histórico** A integração de F1.5–F2.5 na `main` foi concluída. Qualificar
  fonte UTC verificável ficou opcional no backlog.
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
| 00.0–01.4 | integrated | `main` (baseline `aa36d77`) | [Histórico](../PROJECT_STATUS.md) | Limites registrados no histórico |
| 01.5 | integrated | `main` em `4fede53` (PR #2) | [Checkpoint](BASELINE-F1.5.md) | Limites registrados no checkpoint |
| Gerência | verified | `ab46708` no origin | [Auditoria](../reviews/manager-pack-migration.md) | Pasta original apta para remoção |
| 01.6 | integrated (transição restrita) | `main` em `4fede53` (PR #2) | [Auditoria](../reviews/phase1.6-market-data.md) | Consumo confirmatório limitado a USD‑M final qualificado |
| 02.1 | integrated | `main` em `4fede53` (PR #3) | [Auditoria](../reviews/phase2.1-quantitative-foundation.md) | — |
| 02.2 | integrated | `main` em `4fede53` (PR #4) | [Gate e catálogo](../reviews/phase2.2-technical-indicators.md) | — |
| 02.3 | integrated | `main` em `4fede53` (PR #5) | [Gate integrado](../reviews/phase2.3-orderflow.md) | Cobertura amostral e limites registrados |
| 02.4 | integrated (PIT histórico USD-M limitado, ADR 0008) | `main` em `4fede53` (PR #6) | [Gate integrado](../reviews/phase2.4-integrated.md) | Evidências históricas USD-M só para pesquisa |
| 02.5 | integrated (USD-M `research_only`, ADR 0008) | `main` em `4fede53` (PR #7) | [Checkpoint](../reviews/phase2.5-feature-engine.md) · [Relatório F2](../reviews/phase2-integrated.md) | PIT USD-M aceito como limitação (ADR 0008) |
| 03.1 | verified (revisão 2026-12-05 sem bloqueante pendente; gate Windows Python 3.14.4, 755 testes rastreados; smokes Spot e USD-M research_only) | `main` em `6460196` | [Checkpoint](../reviews/phase3.1-regimes.md) | Não bloqueantes N4–N9; correlação/rotação/dominância bloqueadas |
| 03.2 | verified (revisão 2026-12-05 sem bloqueante pendente; gate Windows Python 3.14.4, 785 testes rastreados; smoke nos snapshots auditados F2.3/F2.4) | `main` (commit da F3.2) | [Checkpoint](../reviews/phase3.2-smart-money-liquidity.md) | Não bloqueantes N1–N6; fluxos externos reservados para F8 |
| 03.3 | verified (revisão 2026-12-05 sem bloqueante pendente; gate Windows Python 3.14.4, 835 testes rastreados; smoke em coleta nova USD-M research_only) | `main` (commit da F3.3) | [Checkpoint](../reviews/phase3.3-derivatives-intelligence.md) | Não bloqueantes pendentes no checkpoint; vencimentos sem fonte; basis perp/spot sem regra |
| 03.4 | verified (escopo parcial explícito; revisão 2026-12-06 sem bloqueante pendente; gate Windows Python 3.14.4, 851 testes rastreados; smoke de 24 h Binance+OKX research_only) | `main` (commit da F3.4) | [Checkpoint](../reviews/phase3.4-anomaly-cross-venue.md) | Taxas reais de transient/add-cancel/mirror pendentes (coleta com relógio qualificado); FVG 1m pouco seletivo |
| 03.5 | verified (revisão 2026-12-06 sem bloqueante pendente; gate Windows Python 3.14.4, 876 testes rastreados; smoke de 60 dias Binance Spot 5m research_only, eventos retrospectivos) | `main` (commit da F3.5) | [Checkpoint](../reviews/phase3.5-sessions-events.md) | LSE sem horário oficial; verificador sem checagem de coluna; virada de mês sem dado real; relógio do PC sem NTP |
| 03.6 | verified (revisão 2026-12-06: B1–B3 corrigidos, B4 documentado; gate Windows Python 3.14.4, 899 testes rastreados; smoke em 297 cortes reais research_only; gate F3 aprovado para pesquisa) | `main` (commit da F3.6) | [Checkpoint](../reviews/phase3.6-market-fusion.md) · [Relatório F3](../reviews/phase3-integrated.md) | v1 sem ranking em dado real (uma população); `known_at` no contrato; embargo dev/holdout |
| 04.3 | verified (revisão 2026-12-08: B1–B6 corrigidos; gate Windows Python 3.14.4, 1.006 testes rastreados; smoke em 4.424 intenções reais research_only; gate F4 aprovado para pesquisa) | `main` em `cfa419e` | [Checkpoint](../reviews/phase4.3-risk-engine.md) | N5; netting; book real; specs da venue |
| 05.1 | verified (revisão 2026-12-08: B1–B3 corrigidos; gate Windows Python 3.14.4, 1.045 testes rastreados; smoke no store da F4.2 research_only) | `main` em `bb2c3e8` | [Checkpoint](../reviews/phase5.1-causal-replay.md) | Sem dado observado elegível para confirmatório; N4/N5 documentados |
| 05.2 | verified (revisão 2026-12-08: B1–B3 corrigidos; gate Windows Python 3.14.4, 1.137 testes; smoke no dataset reconstruído research_only) | `main` em `f4ff831` | [Checkpoint](../reviews/phase5.2-execution-simulator.md) | Custo do risco vs simulador; só candles |
| 05.3 | implemented (sem commit; gate 1.176 testes; revisão sem bloqueante; desvio de entrada resolvido) | `main` local | [Checkpoint](../reviews/phase5.3-performance.md) | Aprovação de publicação; margem/funding no benchmark |
| 05.4 | implemented (sem commit; revisão: 4 bloqueantes corrigidos; gate 1.226 testes; smoke real inconclusivo) | `main` local | [Checkpoint](../reviews/phase5.4-event-study.md) · [Gate F5](../reviews/phase5-integrated.md) | Aprovação de publicação; dados prospectivos |
| 06.1–06.2 | verified (revisão: 4 bloqueantes corrigidos; gate 1.293 testes; smoke real research_only) | `main` | [Checkpoint](../reviews/phase6-optimization-validation.md) | Dados prospectivos; bloqueantes abertos no checkpoint |
| 07.1 | verified (revisão: 2 bloqueantes corrigidos; gate 1.301 testes; smoke real exploratory) | `main` em `20cb37a` | [Checkpoint](../reviews/phase7.1-paper-engine.md) | Aprovação de publicação; funding atrasado; sem book ao vivo |
| 07.2 | implemented (sem commit; gate 1.308 testes; soak real exploratory; gate F7 consolidado) | `main` local | [Checkpoint](../reviews/phase7.2-paper-monitoring.md) · [Gate F7](../reviews/phase7-integrated.md) | Aprovação de publicação; sem estratégia aprovada; sem book ao vivo |
| 08.1 | verified (revisão: 1 bloqueante corrigido; gate 1.326 testes; smoke real FRED) | `main` em `57592b8` | [Checkpoint](../reviews/phase8.1-macro-intelligence.md) | Aprovação de publicação; sem consenso; só FRED |
| 08.2 | verified (revisão: 2 bloqueantes corrigidos; gate 1.341 testes; smoke real mempool.space) | `main` em `52d6010` | [Checkpoint](../reviews/phase8.2-bitcoin-onchain.md) | Aprovação de publicação; sem Bitcoin Core; métricas avançadas não qualificadas |
| 08.3 | verified (revisão: 4 bloqueantes corrigidos; gate 1.360 testes; smoke real SEC/Fed/BCE) | `main` em `8b2b138` | [Checkpoint](../reviews/phase8.3-news-events.md) | Aprovação de publicação; GDELT; sem fornecedor licenciado |
| 08.4 | verified (revisão: 3 bloqueantes corrigidos; gate 1.378 testes; smoke offline) | `main` em `c368802` | [Checkpoint](../reviews/phase8.4-ai-intelligence.md) | Aprovação de publicação; sem provedor real |
| 08.5 | verified (revisão: 3 bloqueantes corrigidos; gate 1.393 testes; EH-04 inconclusivo; gate F8) | `main` em `b6b5d01` | [Checkpoint](../reviews/phase8.5-context-studies.md) · [Gate F8](../reviews/phase8-integrated.md) | Aprovação de publicação; convenções e pesos não validados |
| 09.1–09.4 | integrated (revisão independente corrigida; gate 1.414 testes; soak 1 h ok; gate F9) | `main` em `bc13265` | [Gate F9](../reviews/phase9-integrated.md) | Soak 24 h opcional; Linux/ARM64; auditoria de CVEs | — | [Índice](../roadmap/INCREMENTOS.md) | Dependências e gates por incremento |
