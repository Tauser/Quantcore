# Roadmap

A Fase 0 está implementada e validada localmente, com ressalva de confirmação do autocarregamento dos perfis individuais do Codex. A Fase 1.1 entregou REST público Binance Spot e SQLite. Streaming e os demais incrementos da Fase 1, assim como as fases 2–9, seguem planejados. O [status](PROJECT_STATUS.md) e a [validação](VALIDATION.md) registram evidências e limitações. Cada fase deve demonstrar seus critérios de saída e dependências.

| Fase | Entrega | Critério de saída |
| --- | --- | --- |
| 0 — Fundação | Ambiente, arquitetura, documentação, agentes, skills, contratos e API mínima. | Verificador local executado com sucesso, smoke HTTP e revisão crítica registrados. |
| 1 — Market Data | Binance pública, histórico, streaming, qualidade, persistência e recuperação. | Coleta real rastreável, deduplicação e recuperação demonstradas, com métricas de qualidade. |
| 2 — Quantitative Engine | Indicadores fundamentais, valores de referência e atualização incremental. | Fórmulas, janelas e exemplos de referência rastreáveis, com paridade lote/incremental. |
| 3 — Market Intelligence | Regimes, tendência, volatilidade e multi-timeframe. Incrementos de microestrutura, liquidez, derivativos, anomalias e sessões (MI-01 a MI-04 e MI-08), seguidos da primeira fusão (MI-09). | Classificação e fusão reproduzíveis com dados elegíveis, cobertura explícita, controle de dupla contagem e abstenção. |
| 4 — Strategy e Risk | Contratos, estratégias iniciais, sinais explicáveis e políticas de risco. | Entradas rastreáveis, decisões reproduzíveis e limites de risco verificados em fronteiras. |
| 5 — Backtesting e Performance | Simulação histórica, execução, custos, métricas, benchmarks e Event Study inicial (MI-10). | Experimento reproduzível com execução restrita pela informação disponível, custos contabilizados, premissas auditáveis e avaliação de eventos com incerteza explícita. |
| 6 — Optimization | Busca, walk-forward, robustez e avaliação fora da amostra. | Conjunto final separado, sensibilidade e múltiplos testes documentados, revisão baseada em critérios predefinidos. |
| 7 — Paper Trading | Simulação em tempo real, carteira, persistência e monitoramento de desempenho. | Reconciliação após interrupção e reentrega demonstrada com entradas reais rastreáveis. |
| 8 — AI Intelligence e contexto ampliado | Macro, Bitcoin on-chain e notícias (MI-05 a MI-07). Ampliar sessões e eventos, fusão e estudos (MI-08 a MI-10). Preservar sentimento, contexto e relatórios. | Afirmações rastreáveis, calendário e vintages demonstrados, cobertura de notícias e reorgs tratada e estudos contextuais avaliados fora da amostra. |
| 9 — Production Engineering | APIs completas, segurança, observabilidade, carga, implantação e recuperação. | Evidências de controle de acesso, capacidade, recuperação e implantação em ambiente declarado. |

A Fase 1.1 estabeleceu OHLCV público da Binance como primeiro incremento. Trades,
book e derivativos entram por cobertura e dependência demonstradas. A Fase 3 entrega uma
fusão parcial com as famílias disponíveis. Estudos da Fase 5 começam com os eventos
observáveis e são ampliados na Fase 8 conforme fontes e vintages forem qualificados.
A [ordem de implementação](BACKLOG.md) depende de autorização para cada próximo escopo.
