# Backlog priorizado

A ordem abaixo segue dependências técnicas e o [roadmap](ROADMAP.md). A Fase 0 está implementada e validada localmente; resta confirmar o autocarregamento dos perfis individuais numa nova sessão do Codex. Itens posteriores permanecem planejados; o escopo autorizado desta entrega se limita à Fase 0.

| Prioridade e fase | Item | Entrega e evidência esperada |
| --- | --- | --- |
| P0 · F0 | Fundação e API & Event inicial | Ambiente Python 3.14, registros de agentes e skills, contratos fundamentais, configurações, logs, liveness e OpenAPI. Registrar resultado do verificador, smoke HTTP e revisão. |
| P1 · F1 | Market Data — OHLCV | Binance pública como primeira fonte. Verificar documentação oficial da fonte no início da integração. Implementar backfill REST, streaming WebSocket, símbolos canônicos, semântica temporal, estados parcial/final, procedência e qualidade. Demonstrar dados reais rastreáveis. |
| P1 · F1 | Market Data — persistência e recuperação | SQLite e migrações. Verificar deduplicação, conflitos, detecção de gaps, reprocessamento, reconexão, rate limiting e retomada consistente. |
| P1 · F1 | Market Data — ampliação do contrato | Trades, order book e spread com critérios de sequência e disponibilidade. Incluir funding, open interest e liquidações quando a fonte e o mercado suportarem. Adotar Bybit, OKX e outras fontes após estabelecer testes reutilizáveis e prioridade de cobertura. |
| P2 · F2 | Quantitative Engine | Catalogar e validar os indicadores de [modelos quantitativos](QUANTITATIVE_MODELS.md). Demonstrar referência independente e atualização incremental. |
| P2 · F3 | Market Intelligence Engine | Regimes, força de tendência, volatilidade, suportes e resistências, rompimentos, anomalias, rotação, correlação, dominância, liquidez, desequilíbrio do book e multi-timeframe. Verificar cobertura, alinhamento e disponibilidade dos insumos. |
| P2 · F4 | Strategy Engine | Adotar contrato versionado, catálogo priorizado e evidência rastreável por decisão. Cobrir invalidação, validade e saída sem sinal. [Estratégias](STRATEGIES.md) |
| P2 · F4 | Risk Engine | Dimensionamento, exposição, risco por operação, correlação, concentração, volatilidade, drawdown, circuit breakers, relação risco/retorno e bloqueios por dados desatualizados. [Políticas e aceite](RISK_MANAGEMENT.md) |
| P2 · F5 | Backtesting Engine | Execução simulada com custos, latência, liquidez, ordens sem execução e preenchimento parcial. Avaliação cronológica, revisão dos vieses e benchmark sob hipóteses declaradas. |
| P2 · F5 e F7 | Performance Engine | Medir desempenho histórico e simulado em tempo real. Registrar aplicabilidade, amostra, intervalos de confiança e cortes por regime, ativo e timeframe. [Métricas](BACKTESTING.md) |
| P2 · F6 | Optimization Engine | Grid Search, Random Search, otimização bayesiana, walk-forward, análise de sensibilidade, estabilidade, penalização por complexidade e controle de múltiplos testes. Revisar resultado fora da amostra. |
| P2 · F7 | Paper Trading Engine | Carteiras e execuções simuladas sobre dados reais, taxas, PnL, auditoria, reconciliação, reinício e comparação. [Paper trading](PAPER_TRADING.md) |
| P3 · F8 | AI Intelligence Engine | Notícias, sentimento, eventos, contexto, explicação, relatório, comparação de evidências e contradições. Auditar procedência e testar conteúdo externo não confiável. |
| P3 · F9 | API & Event Engine e operação | Evoluir REST versionado, WebSocket, eventos, paginação, autenticação, controle de acesso, erros e health checks. Avaliar MCP com caso de uso. Verificar observabilidade, carga, estabilidade, recuperação e implantação. |

Aprendizado de máquina, novas exchanges, bancos adicionais e distribuição entre plataformas entram por requisitos comprovados nas fases correspondentes. Hardware, interface gráfica e operações com dinheiro real estão fora do escopo atual.
