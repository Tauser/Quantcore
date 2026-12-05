# Backlog priorizado

O backlog descreve entregas priorizadas e evidências esperadas. A sequência
executável e suas dependências estão no [índice](INCREMENTOS.md). O
[estado operacional](../execution/STATE.md) registra o progresso e os bloqueios.

| Prioridade e fase | Item | Entrega e evidência esperada |
| --- | --- | --- |
| P0 · F0 | Fundação e API & Event inicial | Ambiente Python 3.14, registros de agentes e skills, contratos fundamentais, configurações, logs, liveness e OpenAPI. Registrar resultado do verificador, smoke HTTP e revisão. |
| P1 · F1.1 | Market Data — Binance Spot REST | Catálogo de símbolos negociáveis e backfill OHLCV paginado, UTC, Decimal, procedência, classificação parcial/final, rate limiting por cliente e retry. Smoke público confirmou coleta real. |
| P1 · F1.1 | Market Data — persistência e qualidade REST | SQLite v1 por chave lógica, gravação transacional por página, detecção de gaps e dados desatualizados, deduplicação, tratamento de conflitos e replay idempotente após interrupção. |
| P1 · F1.2 | Market Data — streaming e recuperação contínua | CLI assíncrona, armazenamento compatível com OHLCV v1/v2, checkpoint de recuperação, auditoria de conflitos e métricas. Gate offline cobriu reconexão e retomada. Smoke público confirmou finais REST e WebSocket. |
| P1 · F1.3 | Market Data — confiabilidade e estabilidade Spot | Auditoria em `a07f9d9` e smoke externo de uma hora. Aplicar a auditoria da Fase 1.5 ao banco original para identificar os 68 candles. Validar WAL com SQLite corrigido e prolongar a medição de memória. |
| P1 · F1.4 | Market Data — derivativos Binance USD‑M | Integração auditada em `aa36d77`. Contratos v1, REST paginado, WebSocket, SQLite v3 e coletas públicas. A Fase 1.5 acrescenta recuperação automática de candles e polling periódico. |
| P1 · F1.5 | Market Data — microestrutura Binance | Trades, book, OHLCV ampliado, evidência pós-commit e CLI. Gate, benchmark e smokes Spot e USD‑M registrados. Medir cobertura de trades, retenção, carga sustentada e estabilidade do armazenamento. |
| P1 · F1 | Market Data — expansão para outras venues | Priorizar funding, open interest, liquidações e microestrutura em outras fontes após comparar cobertura e verificar contratos reutilizáveis. |
| P3 · F2 (opcional) | Prova UTC de visibilidade USD-M | Carimbo RFC 3161 por autoridade avaliada para capturas novas, com medida do impacto da barreira na ingestão. Exige nova decisão e ADR; o histórico permanece `research_only`. [ADR 0008](../adr/0008-limitacao-utc-usdm.md) |
| P2 · F2 | Quantitative Engine | Estatísticas e janelas em 2.1, indicadores em 2.2, microestrutura em 2.3, derivativos em 2.4 e features em 2.5. Demonstrar referência independente, atualização incremental e elegibilidade em [modelos quantitativos](../QUANTITATIVE_MODELS.md). |
| P2 · F3 | Market Intelligence Engine | Regimes, força de tendência, volatilidade, suportes e resistências, rompimentos, anomalias, rotação, correlação, dominância, liquidez, desequilíbrio do book e multi-timeframe. Verificar cobertura, alinhamento e disponibilidade dos insumos. |
| P2 · F3 | MI-01 a MI-04 — Smart Money, Liquidity, Derivatives e Anomaly | Após qualificar trades, book e feeds de derivativos, verificar sequência, convenções, comparabilidade entre venues e falsos positivos. Incorporar fluxos institucionais, ETFs, stablecoins e entidades conforme a cobertura de fontes amadureça. |
| P2 · F3 e F8 | MI-08 — Market Session & Event | Começar por calendários e fechamentos de mercado. Ampliar para divulgações econômicas e demais eventos com origem e versões auditáveis. Testar mudança de fuso, feriados e mudanças de agenda. |
| P2 · F3 e F8 | MI-09 — Market Fusion | Entregar primeira fusão após evidências versionadas de F3. Validar dependência entre famílias, conflitos, invalidação e abstenção antes de consumo por Strategy e Risk. Incorporar novas famílias na F8. [Especificação](../MARKET_FUSION.md) |
| P2 · F4 | Strategy Engine | Adotar contrato versionado, catálogo priorizado e evidência rastreável por decisão. Cobrir invalidação, validade e saída sem sinal. [Estratégias](../STRATEGIES.md) |
| P2 · F4 | Risk Engine | Dimensionamento, exposição, risco por operação, correlação, concentração, volatilidade, drawdown, circuit breakers, relação risco/retorno e bloqueios por dados desatualizados. [Políticas e aceite](../RISK_MANAGEMENT.md) |
| P2 · F5 | Backtesting Engine | Execução simulada com custos, latência, liquidez, ordens sem execução e preenchimento parcial. Avaliação cronológica, revisão dos vieses e benchmark sob hipóteses declaradas. |
| P2 · F5 e F8 | MI-10 — Event Study | Reutilizar replay causal para primeiros estudos de microestrutura e sessões. Ampliar a macro, notícias e Bitcoin com fontes qualificadas. Registrar hipóteses, controles, intervalos, múltiplos testes e validação fora da amostra. [Protocolo](../RESEARCH_HYPOTHESES.md) |
| P2 · F5 e F7 | Performance Engine | Medir desempenho histórico e simulado em tempo real. Registrar aplicabilidade, amostra, intervalos de confiança e cortes por regime, ativo e timeframe. [Métricas](../BACKTESTING.md) |
| P2 · F6 | Optimization Engine | Grid Search, Random Search, otimização bayesiana, walk-forward, análise de sensibilidade, estabilidade, penalização por complexidade e controle de múltiplos testes. Revisar resultado fora da amostra. |
| P2 · F7 | Paper Trading Engine | Carteiras e execuções simuladas sobre dados reais, taxas, PnL, auditoria, reconciliação, reinício e comparação. [Paper trading](../PAPER_TRADING.md) |
| P3 · F8 | MI-05 a MI-07 — Macro, Bitcoin e notícias | Priorizar releases e vintages macro, cadeia e mempool observáveis, comunicados verificáveis e calendários licenciados. Qualificar proxies, métricas por entidade e agregadores antes de ampliar cobertura. [Fontes candidatas](../DATA_SOURCE_REGISTRY.md) |
| P3 · F8 | AI Intelligence Engine | Notícias, sentimento, eventos, contexto, explicação, relatório, comparação de evidências e contradições. Auditar procedência e testar conteúdo externo não confiável. |
| P3 · F9 | API & Event Engine e operação | Evoluir REST versionado, WebSocket, eventos, paginação, autenticação, controle de acesso, erros e health checks. Avaliar MCP com caso de uso. Verificar observabilidade, carga, estabilidade, recuperação e implantação. |

Aprendizado de máquina, novas exchanges, bancos adicionais e distribuição entre plataformas entram por requisitos comprovados nas fases correspondentes. Hardware, interface gráfica e operações com dinheiro real estão fora do escopo atual.
