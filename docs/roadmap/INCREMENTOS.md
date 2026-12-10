# Índice executivo e dependências

A ordem abaixo é a sequência preferencial. O gerente valida o estado real e pula apenas entregas comprovadamente encerradas; não reinicia fases 0/1. O [estado da execução](../execution/STATE.md) registra o escopo autorizado, o progresso e a próxima ação. A F10 foi autorizada pelo [ADR 0012](../adr/0012-painel-web-e-mercado-ao-vivo.md). Cada prompt é lido sob demanda. As dependências são gates, não mera ordem de arquivos.

| ID | Incremento | Dependência | Natureza |
| --- | --- | --- | --- |
| 00.0 | [Fundação e governança — referência de auditoria](prompts/00.0-fundacao.md) | Fase 0 já implementada | Referência concluída com ressalvas |
| 01.1 | [Binance Spot REST — referência de auditoria](prompts/01.1-spot-rest.md) | F0 | Referência concluída com ressalvas |
| 01.2 | [Streaming Spot — referência de auditoria](prompts/01.2-spot-stream.md) | 1.1 | Referência concluída com ressalvas |
| 01.3 | [Confiabilidade — referência de auditoria](prompts/01.3-reliability.md) | 1.2 | Referência concluída com ressalvas |
| 01.4 | [Dados USD-M — referência de auditoria](prompts/01.4-futures-data.md) | 1.3 | Referência concluída com ressalvas |
| 01.5 | [Microestrutura — referência de auditoria](prompts/01.5-microstructure-data.md) | 1.4 | Referência concluída com ressalvas |
| 01.6 | [Gate integrado Market Data e transição](prompts/01.6-encerramento-market-data.md) | 1.1–1.5 implementadas, ver Git real | Verificar transição |
| 02.1 | [Quantitative Foundation](prompts/02.1-quantitative-foundation.md) | 1.6 | Execução condicionada aos gates |
| 02.2 | [Technical Indicators](prompts/02.2-technical-indicators.md) | 2.1 | Execução condicionada aos gates |
| 02.3 | [Order Flow & Microstructure Metrics](prompts/02.3-orderflow-microstructure.md) | 2.2 e dados micro elegíveis | Execução condicionada aos gates |
| 02.4 | [Derivatives Quantitative Metrics](prompts/02.4-derivatives-metrics.md) | 2.3 e USD-M elegível | Execução condicionada aos gates |
| 02.5 | [Feature Engine & Multi-Timeframe Integration](prompts/02.5-feature-engine.md) | 2.1–2.4 | Execução condicionada aos gates |
| 03.1 | [Regimes, tendência e contexto de mercado](prompts/03.1-regimes-trend.md) | F2 gate | Execução condicionada aos gates |
| 03.2 | [MI-01 / MI-02 — Smart Money e Liquidez](prompts/03.2-smart-money-liquidity.md) | 3.1 e 2.3 | Execução condicionada aos gates |
| 03.3 | [MI-03 — Derivatives Intelligence](prompts/03.3-derivatives-intelligence.md) | 3.1 e 2.4 | Execução condicionada aos gates |
| 03.4 | [MI-04 — Anomalias e comparação entre venues](prompts/03.4-anomaly-cross-venue.md) | 3.2–3.3 | Execução condicionada aos gates |
| 03.5 | [MI-08 — Sessões e eventos de mercado](prompts/03.5-sessions-events.md) | 3.1 | Execução condicionada aos gates |
| 03.6 | [MI-09 — Market Fusion inicial](prompts/03.6-market-fusion.md) | 3.1–3.5; fontes opcionais ausentes explícitas | Execução condicionada aos gates |
| 04.1 | [Strategy Engine — contratos e catálogo inicial](prompts/04.1-strategy-contracts.md) | F3 gate | Execução condicionada aos gates |
| 04.2 | [Estratégias complementares e composição](prompts/04.2-strategy-catalog.md) | 4.1 | Execução condicionada aos gates |
| 04.3 | [Risk Engine — políticas e integração de decisão](prompts/04.3-risk-engine.md) | 4.1–4.2 | Execução condicionada aos gates |
| 05.1 | [Backtesting — dataset e replay causal](prompts/05.1-causal-replay.md) | F4 gate | Execução condicionada aos gates |
| 05.2 | [Simulador de execução, custos e carteira histórica](prompts/05.2-execution-simulator.md) | 5.1 | Execução condicionada aos gates |
| 05.3 | [Performance Engine e experimentos reproduzíveis](prompts/05.3-performance.md) | 5.2 | Execução condicionada aos gates |
| 05.4 | [MI-10 — Event Study inicial](prompts/05.4-event-study-initial.md) | 5.1–5.3 e F3 | Execução condicionada aos gates |
| 06.1 | [Optimization — busca e orçamento experimental](prompts/06.1-optimization-search.md) | F5 gate | Execução condicionada aos gates |
| 06.2 | [Walk-forward, robustez e aprovação de modelos](prompts/06.2-walk-forward.md) | 6.1 | Execução condicionada aos gates |
| 07.1 | [Paper Trading — execução em tempo real](prompts/07.1-paper-engine.md) | F6 gate | Execução condicionada aos gates |
| 07.2 | [Paper Trading — monitoramento e comparação](prompts/07.2-paper-performance.md) | 7.1 | Execução condicionada aos gates |
| 08.1 | [MI-05 — Global Macro Intelligence](prompts/08.1-macro-intelligence.md) | F7 gate; MI-08 | Execução condicionada aos gates |
| 08.2 | [MI-06 — Bitcoin Blockchain Intelligence](prompts/08.2-bitcoin-onchain.md) | F7 gate; F5 Event Study | Execução condicionada aos gates |
| 08.3 | [MI-07 — Notícias, geopolítica e eventos institucionais](prompts/08.3-news-geopolitics.md) | F7 gate; fontes e calendário | Execução condicionada aos gates |
| 08.4 | [AI Intelligence — explicações e relatórios](prompts/08.4-ai-intelligence.md) | 8.1–8.3; Feature/Fusion/Strategy/Risk | Execução condicionada aos gates |
| 08.5 | [MI-08/09/10 — Fusão contextual e estudos ampliados](prompts/08.5-context-fusion-event-study.md) | 8.1–8.4; F3/F5 | Execução condicionada aos gates |
| 09.1 | [API & Event Engine — contratos públicos internos](prompts/09.1-api-event-engine.md) | F8 gate | Execução condicionada aos gates |
| 09.2 | [Segurança, observabilidade e limites operacionais](prompts/09.2-security-observability.md) | 9.1 | Execução condicionada aos gates |
| 09.3 | [Persistência, retenção, escala e recuperação](prompts/09.3-storage-production.md) | 9.1–9.2 | Execução condicionada aos gates |
| 09.4 | [Implantação headless e auditoria final](prompts/09.4-deployment-release.md) | 9.1–9.3 | Execução condicionada aos gates |
| 10.0 | [Pós-F9 — planejamento original](prompts/10.0-opcional-produto.md) | F9 gate | Substituído pelo ADR 0012 |
| 10.1 | [Base na API e mercado ao vivo em memória](../adr/0012-painel-web-e-mercado-ao-vivo.md) | F9 gate | Autorizado em 2026-12-10 |
| 10.2 | Painel: gráfico, tipos, tempos, lista de ativos e grade | 10.1 | Autorizado |
| 10.3 | Indicadores, desenhos, comparação e replay | 10.2 | Autorizado |
| 10.4 | Livro, negócios, derivativos, alertas e rastreador | 10.2 | Autorizado |
| 10.5 | Inteligência, paper e laboratório de estratégias | 10.2 | Autorizado |
| 10.6 | Acabamento, acessibilidade e gate F10 | 10.3–10.5 | Autorizado |

## Matriz de cobertura MI

| Requisito | Entrega principal | Expansão/validação |
| --- | --- | --- |
| MI-01 Smart Money | 3.2 | 8.2–8.3, 8.5 |
| MI-02 Liquidez | 3.2 | 5.4, 8.5 |
| MI-03 Derivativos | 3.3 | 5.4, 8.5 |
| MI-04 Anomalias | 3.4 | 5.4, 8.5 |
| MI-05 Macro | 8.1 | 8.5 |
| MI-06 Bitcoin | 8.2 | 8.5 |
| MI-07 Notícias | 8.3 | 8.4–8.5 |
| MI-08 Sessões/eventos | 3.5 | 8.1, 8.5 |
| MI-09 Fusão | 3.6 | 8.5 |
| MI-10 Event Study | 5.4 | 8.5 |

Os gates integrados de F2, F3, F4, F5, F6, F7, F8 e F9 constam nos últimos incrementos de cada fase. Em caso de fonte opcional indisponível, mantenha a parte afetada explicitamente bloqueada; não trate a implementação de contrato como integração real.
