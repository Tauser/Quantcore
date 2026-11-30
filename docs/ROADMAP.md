# Roadmap

A Fase 0 está implementada e validada localmente, com ressalva de confirmação do autocarregamento dos perfis individuais do Codex. Fases 1–9 são planejadas. O [status](PROJECT_STATUS.md) e a [validação](VALIDATION.md) registram evidências e limitações. Cada fase deve demonstrar seus critérios de saída e dependências.

| Fase | Entrega | Critério de saída |
| --- | --- | --- |
| 0 — Fundação | Ambiente, arquitetura, documentação, agentes, skills, contratos e API mínima. | Verificador local executado com sucesso, smoke HTTP e revisão crítica registrados. |
| 1 — Market Data | Binance pública, histórico, streaming, qualidade, persistência e recuperação. | Coleta real rastreável, deduplicação e recuperação demonstradas, com métricas de qualidade. |
| 2 — Quantitative Engine | Indicadores fundamentais, valores de referência e atualização incremental. | Fórmulas, janelas e exemplos de referência rastreáveis, com paridade lote/incremental. |
| 3 — Market Intelligence | Regimes, tendência, volatilidade, liquidez, anomalias e multi-timeframe. | Classificação reproduzível com cobertura e regra temporal demonstradas. |
| 4 — Strategy e Risk | Contratos, estratégias iniciais, sinais explicáveis e políticas de risco. | Entradas rastreáveis, decisões reproduzíveis e limites de risco verificados em fronteiras. |
| 5 — Backtesting e Performance | Simulação histórica, execução, custos, métricas e comparação com benchmarks. | Experimento reproduzível com execução restrita pela informação disponível, custos contabilizados e premissas auditáveis. |
| 6 — Optimization | Busca, walk-forward, robustez e avaliação fora da amostra. | Conjunto final separado, sensibilidade e múltiplos testes documentados, revisão baseada em critérios predefinidos. |
| 7 — Paper Trading | Simulação em tempo real, carteira, persistência e monitoramento de desempenho. | Reconciliação após interrupção e reentrega demonstrada com entradas reais rastreáveis. |
| 8 — AI Intelligence | Notícias, eventos, sentimento, contexto e relatórios. | Afirmações quantitativas rastreáveis, ausência de evidência informada e testes com conteúdo externo adversarial. |
| 9 — Production Engineering | APIs completas, segurança, observabilidade, carga, implantação e recuperação. | Evidências de controle de acesso, capacidade, recuperação e implantação em ambiente declarado. |

Consultar o [backlog](BACKLOG.md) para prioridade e escopo de cada motor.
