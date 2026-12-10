# QUANT CORE — handoff

Atualizado em 2026-12-08 (America/Sao_Paulo).

- Gerência integrada à estrutura oficial. As fases 2 a 9 têm autorização
  sequencial conforme o [ADR 0007](docs/adr/0007-governanca-e-execucao.md).
- Gate 1.6 aprovado para a transição restrita à F2.1 em branch dependente.
  Candles Spot seguem bloqueados para consumo confirmatório.
  [Auditoria](docs/reviews/phase1.6-market-data.md)
- F2.1 verificada na branch `codex/quantitative-foundation`. O gate passou
  com 320 testes e o smoke confirmou 110 médias com dados reais.
  [Auditoria](docs/reviews/phase2.1-quantitative-foundation.md)
- F2.2 verificada na branch `codex/technical-indicators`. O catálogo tem
  44 indicadores, gate com 406 testes e smoke de 524 resultados reais.
  [Auditoria](docs/reviews/phase2.2-technical-indicators.md)
- F2.3 verificada com 466 testes, 3.528 trades e 379 estados de book.
  Um teste de reconexão teve timeout sob carga e passou no gate serial.
  [Validação](docs/reviews/phase2.3-orderflow.md)
- F2.4 verificada na branch própria. Gate com 486 testes; evidências reais
  e sintéticas e restrições estão na [auditoria integrada](docs/reviews/phase2.4-integrated.md).
  Integração com main pendente.
- F2.5 verificada na branch `codex/quantitative-feature-engine`; consulte
  o [checkpoint](docs/reviews/phase2.5-feature-engine.md) para realizações e
  pendências. O [relatório integrado da F2](docs/reviews/phase2-integrated.md)
  foi aprovado com 772 testes. A integração na `main` foi concluída e a F3.1 começou.
- Em 2026-12-05 o Product Owner aceitou a falta de prova UTC USD-M como
  limitação ([ADR 0008](docs/adr/0008-limitacao-utc-usdm.md)). USD-M segue
  `research_only` com bloqueio confirmatório em código; a prova RFC 3161
  (`utc_timestamp.py`, `utc_window.py`, não commitados) ficou opcional.
- Uma corrida no certificado USD-M impede comprovar visibilidade histórica
  por seu timestamp isolado; afeta o consumo confirmatório PIT e as evidências
  históricas da F2.4. [Achado](docs/reviews/phase2.5-feature-engine.md#achado-causal-em-revisão)
- OI/funding podem ser recalculados a partir de recibo. Um smoke com relógio
  público reproduziu o bundle de OI a partir do recibo v2 persistido. A
  incerteza excedeu a duração entre os marcos sob barreira. Qualificação UTC
  e identidade da origem continuam pendentes para uso PIT confirmatório.
- O catálogo executa estatísticas, normalizações, indicadores, trades e
  OI/funding pelos adaptadores documentados. O book e os trades estão alinhados
  no DAG. Long/short e liquidações têm replay de pesquisa com recibos, e
  sete bundles foram reproduzidos com recibos reais. O gate integrado segue pendente. [Motor de features](docs/FEATURE_ENGINE.md)
- Cortes lógicos persistidos e capturas conjuntas preservam visões locais
  para pesquisa. A prova UTC dos certificados permanece pendente.
- Leituras USD-M confirmatórias estão bloqueadas por padrão. O basis de
  mark/index foi testado em 118 pares com recibos conjuntos para pesquisa.
- Intervalos de relógio declarados têm cálculo exato e vínculo ao resultado,
  mas ainda são condicionais e não comprovam visibilidade UTC ou cobertura.
- F1.5–F2.5 integradas na `main` em 2026-12-05 (PRs #2 a #7, `4fede53`).
- F3.1 iniciada na `main`: contrato de evidência e
  classificadores de tendência, momentum, volatilidade, níveis, rompimento,
  divergência e multi-timeframe, com testes sintéticos e smoke Spot de
  pesquisa. Gate no Windows aprovado em 2026-12-05 (751 testes rastreados).
  Revisão independente e smoke USD-M em 2026-12-05: volatilidade v2 com
  `transition`, vocabulário de estados fechado, MTF com versão única, 23 testes;
  gate 755 rastreados. F3.1 `verified`; correções em `6460196`.
  [Checkpoint](docs/reviews/phase3.1-regimes.md)
- F3.2 `verified` na `main` em 2026-12-05. Evidências de fluxo e liquidez:
  - trades: pressão, absorção, sweep, acumulação/distribuição e spot/futures;
  - livro: profundidade e resiliência;
  - liquidações observadas.

  Todas se abstêm com cobertura ruim. Os fluxos externos ficam como contrato ausente
  até a F8. A revisão independente corrigiu três bloqueantes. O gate deu 785 testes
  rastreados. [Checkpoint](docs/reviews/phase3.2-smart-money-liquidity.md)
- F3.3 `verified` na `main` em 2026-12-05. Evidências de derivativos:
  - funding, premium mark/index, posicionamento e divergência preço/OI;
  - extremos relativos, proxy de alavancagem declarado e mudanças simultâneas;
  - fragilidade e padrões compatíveis com squeeze e cascata, sempre `hypothesis`.

  Vencimentos ficam como contrato ausente. A revisão independente corrigiu dois
  bloqueantes. Gate no Windows aprovado em 2026-12-06 (Python 3.14.4; Ruff, mypy em 99 arquivos, 835 testes rastreados, 875 com os utc_*, pip check). Achado do smoke: o histórico REST grava como final a
  vela recém-fechada. [Checkpoint](docs/reviews/phase3.3-derivatives-intelligence.md)
- F3.4 `verified` na `main` em 2026-12-06, com escopo parcial explícito. Entregas:
  - anomalias de velas: spike, stop hunt e FVG;
  - cross-venue Binance × OKX: preço e volume;
  - desequilíbrio transitório, add/cancel e trades espelhados;
  - controles de repetição, sessão e falso positivo.

  A OKX Spot (só velas) é a segunda venue `research_only`
  ([ADR 0009](docs/adr/0009-segunda-venue-okx.md)). O histórico REST USD-M não grava
  mais como final a vela recém-fechada. A revisão corrigiu um bloqueante no stop hunt.
  Gate: 851 testes rastreados. As taxas reais dos detectores de microestrutura ficaram
  pendentes, porque a coleta teve um terço dos recibos sem relógio qualificado.
  Mantenha o serviço Windows Time ativo no PC.
  [Checkpoint](docs/reviews/phase3.4-anomaly-cross-venue.md)
- F3.5 `verified` na `main` em 2026-12-06. Entregas:
  - fusos IANA via `tzdata` ([ADR 0010](docs/adr/0010-calendarios-e-fusos.md));
  - convenções de sessão cripto versionadas e nunca oficiais;
  - calendários oficiais NYSE 2026–2028 e TSE 2026–2027 com versões e `known_at`;
  - eventos previstos, conhecidos e ocorridos;
  - métricas descritivas por sessão, sazonalidade e janelas de evento.

  A LSE ficou fora por falta de horário oficial. Gate: 876 testes rastreados. Os
  calendários foram lidos em 2026-12-06, portanto estudos de eventos anteriores são
  retrospectivos. O relógio do PC estava sem NTP; rode `w32tm /resync` como admin.
  [Checkpoint](docs/reviews/phase3.5-sessions-events.md)
- F3.6 `verified` na `main` em 2026-12-06. A Market Fusion v1 (MI-09):
  - lê as evidências da F3.1–F3.5 por regras versionadas;
  - deduplica republicações e versões;
  - conta uma vez cada população de observações;
  - publica cenários ordinais, risco, fragilidade, contradições, ausências e
    invalidação;
  - abstém-se com motivos;
  - ranqueia só com cobertura comparável.

  A revisão corrigiu três bloqueantes; o quarto (sem `known_at` no contrato) ficou
  documentado. Gate: 899 testes rastreados. No smoke real, a v1 se absteve em todos
  os 297 cortes, porque a direção vinha só das velas. Gate F3 aprovado para pesquisa.
  [Checkpoint](docs/reviews/phase3.6-market-fusion.md) ·
  [Relatório F3](docs/reviews/phase3-integrated.md)
- F4.1 `verified` na `main` em 2026-12-06. Strategy Engine (`quantcore.strategy`):
  - contrato de decisão versionado com abstenção, reason codes e entradas rastreáveis;
  - registry, conflitos, ciclo de sinal idempotente;
  - Trend Following, Breakout, Mean Reversion e Momentum v1, sem claim de eficácia.

  A revisão corrigiu dois bloqueantes. Gate: 928 testes rastreados. No smoke real,
  2.364 sinais em 2.896 cortes, todos bloqueados pela fusão v1 quando fornecida.
  [Checkpoint](docs/reviews/phase4.1-strategy-contracts.md)
- F4.2 `verified` na `main` em 2026-12-06. Catálogo complementar e composição:
  - squeeze, MTF, divergência, volume spike e rotação (universo declarado), de
    referência; liquidity sweep como `hypothesis`, fora do registry padrão;
  - contrato de decisão v2 e composição v1 congelada, sem decisão de risco.

  A revisão corrigiu dois bloqueantes. Gate: 952 testes rastreados. No smoke real
  (7.240 cortes, cinco símbolos), a fusão v1 deixou passar 1.218 de 7.365 sinais.
  Causa (2026-12-07): a Strategy Engine só bloqueava abstenção com `risk_limit:*`; a
  fusão se abstinha em todos os cortes. Corrigido: qualquer abstenção bloqueia
  (`fusion_abstained:<motivo>`), smoke repetido com 0 sinal sob a fusão.
  [Checkpoint](docs/reviews/phase4.2-strategy-catalog.md)
- F4.3 `verified` na `main` (`cfa419e`) em 2026-12-08. Risk Engine
  (`quantcore.risk`): política versionada, carteira hipotética, limites, dimensionamento
  com custos e gap, decisão `approve`/`reduce`/`reject`/`abstain` e circuit breaker.
  A revisão corrigiu seis bloqueantes. Gate: 1.006 testes rastreados. Smoke com 4.424
  intenções reais: sem book, a política padrão abstém e dispara o breaker. Gate F4
  aprovado para pesquisa. [Checkpoint](docs/reviews/phase4.3-risk-engine.md) ·
  [Matriz](docs/RISK.md)
- F5.1 `verified` na `main` (`bb2c3e8`) em 2026-12-08. Dataset congelado e
  replay causal (`quantcore.backtest`):
  - modos observado (commit qualificado) e reconstruído (premissa declarada, nunca
    confirmatório);
  - manifesto com hash externo e relógio simulado;
  - checkpoint e consumo Strategy/Risk/Feature;
  - `known_at` na evidência, que resolve o B4 da F3.6.

  A revisão corrigiu três bloqueantes. Gate: 1.045 testes rastreados. No smoke, o
  backfill só é observado a partir de 2026-12-06, e o reconstruído tem paridade com a
  F4.2. [Checkpoint](docs/reviews/phase5.1-causal-replay.md)
- F5.2 `verified` na `main` (`f4ff831`) em 2026-12-08. Simulador de execução
  (`quantcore.execution`): ordens market/limit/stop, custos, fila conservadora, vela
  ambígua contra a carteira com sensibilidade, ledger idempotente e reconciliável,
  risco integrado. A revisão corrigiu três bloqueantes. Gate: 1.137 testes. No smoke
  (336 cortes reais reconstruídos), ledgers reconciliam, mas 2 de 10 trades a mercado
  passaram do orçamento de risco por custos. [Checkpoint](docs/reviews/phase5.2-execution-simulator.md) ·
  [Referência](docs/EXECUTION.md)
- F5.3 implementada na `main` local, sem commit (aguarda aprovação): Performance Engine
  (`quantcore.performance`): métricas, trades, bootstrap, benchmarks e manifesto reproduzível,
  sem aprovação de estratégia. Revisão: 0 bloqueantes, 4 não bloqueantes corrigidos. Gate:
  1.172 testes. Smoke: alinhar o custo do risco rejeita todos os sinais; entrada a mercado
  ainda passa do orçamento por desvio de preço. [Checkpoint](docs/reviews/phase5.3-performance.md) ·
  [Referência](docs/PERFORMANCE.md)
- Pré-05.4 (2026-12-08, sem commit): desvio de entrada resolvido com `entry_gap_rate` (1 %) no risco e
  `price_protection` no fill a mercado; gate 1.176 testes. Com a margem, o smoke rejeita todos os
  1.393 sinais (pisos intactos). A pendência da F3.3 já estava corrigida na F3.4.
- F5.4 implementada na `main` local, sem commit (aguarda aprovação): Event Study Engine (`quantcore.eventstudy`).
  Revisão: 4 bloqueantes corrigidos. Gate: 1.226 testes. Smoke real inconclusivo por amostra (SES-01, EH-05); EH-03
  não avaliável. Gate F5 consolidado. [Checkpoint](docs/reviews/phase5.4-event-study.md) ·
  [Referência](docs/EVENT_STUDY.md) · [Gate F5](docs/reviews/phase5-integrated.md)
- [AGENTS.md](AGENTS.md#inicialização-e-continuidade) é a entrada permanente.
  Um pedido de continuidade aciona a retomada. Pedidos pontuais seguem o
  escopo indicado.
- Próxima ação registrada no [estado da execução](docs/execution/STATE.md).
  Use o [procedimento de retomada](docs/execution/RETOMAR.md).
- F6 (06.1 e 06.2) integrada na `main`: busca, walk-forward, holdout único, veredito e registry. Gate 1.293 testes; revisão com 4 bloqueantes corrigidos; nenhuma estratégia aprovada. [Checkpoint](docs/reviews/phase6-optimization-validation.md)
- F7.1 implementada na `main` local, sem commit (aguarda aprovação): `quantcore.paper`, paper trading em tempo real sem armazenar dados de mercado. Revisão: 2 bloqueantes corrigidos. Gate 1.301 testes; smoke real de 4 min ok. Próximo: 07.2 (monitoramento e comparação). [Checkpoint](docs/reviews/phase7.1-paper-engine.md) · [Referência](docs/PAPER.md)
- F7.2 implementada na `main` local, sem commit (aguarda aprovação): relatórios, alertas, fleet e divergência paper x replay; gate F7 consolidado, 1.308 testes, soak real ok. Próximo: F8 (08.1 macro). [Gate F7](docs/reviews/phase7-integrated.md)
- F8.1 implementada na `main` local, sem commit: `quantcore.macro` (FRED/ALFRED, vintages, point-in-time, releases). Chave em `.env` (fora do Git). Smoke real ok. Próximo: 08.2 (on-chain Bitcoin). [Checkpoint](docs/reviews/phase8.1-macro-intelligence.md)
- F8.2 implementada na `main` local, sem commit: `quantcore.onchain` (mempool.space, reorg, métricas, avançadas não qualificadas). Próximo: 08.3 (notícias e eventos). [Checkpoint](docs/reviews/phase8.2-bitcoin-onchain.md)
- F8.3 implementada na `main` local, sem commit: `quantcore.news` (notícias, regulação, eventos institucionais). Próximo: 08.4 (IA: explicações e relatórios). [Checkpoint](docs/reviews/phase8.3-news-events.md)
- F8.4 implementada na `main` local, sem commit: `quantcore.ai` (relatórios validados, offline). Próximo: 08.5 (fusão contextual e estudos ampliados). [Checkpoint](docs/reviews/phase8.4-ai-intelligence.md)
- F8.5 implementada na `main` local, sem commit: fusão contextual, EH-04, matriz MI e gate F8. Próximo: F9 (09.1 API e Event Engine). [Gate F8](docs/reviews/phase8-integrated.md)
- F9 implementada na `main` local, sem commit (aguarda aprovação): API, segurança, backup, soak e implantação headless; gate F9 e relatório F0–F9. Depois da publicação a autorização das fases 2 a 9 se encerra. [Gate F9](docs/reviews/phase9-integrated.md)
- 2026-12-10: F9 publicada na `main` (`bc13265`). A autorização das fases 2 a 9 terminou (ADR 0007): nada novo sem pedido explícito.
- 2026-12-10: F10 autorizada ([ADR 0012](docs/adr/0012-painel-web-e-mercado-ao-vivo.md)): painel no estilo TradingView.
  10.1 (mercado ao vivo em memória) e 10.2 (gráfico, tipos, tempos, lista, grade) publicadas na `main` com aprovação. Gate 1.420 testes; `npm test` 5; conferido no navegador com dados públicos.
  Próximo: 10.3 (indicadores, desenhos, comparação, replay).
- 2026-12-10: 10.3 publicada na `main` com aprovação: 43 indicadores, desenhos,
  comparação e replay. Próximo: 10.4 (livro, negócios, derivativos, alertas, rastreador).
- 2026-12-10: 10.4 publicada na `main` com aprovação: livro e negócios ao vivo,
  derivativos USD-M e liquidações (só observação), rastreador e alertas. Próximo: 10.5 (inteligência,
  paper e laboratório).
- 2026-12-10: 10.5 publicada na `main` com aprovação: telas de inteligência
  (regimes ao vivo, contexto, rede, calendário, macro, notícias), paper e laboratório. Próximo: 10.6
  (acabamento, acessibilidade, revisão independente e gate F10).
- 2026-12-10: 10.6 publicada na `main` com aprovação: revisão independente corrigida,
  acessibilidade e [gate F10](docs/reviews/phase10-integrated.md). Dispositivos ficam para plano próprio.
