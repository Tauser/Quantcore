# Referências de planejamento

O pacote foi elaborado a partir do planejamento e das entregas relatadas nesta conversa e da consulta autenticada ao GitHub, no commit `452a0f29e1f935ff7be3a9b37b6673441a15e07e`. Documentos consultados: ROADMAP, MASTER_PLAN, REQUIREMENTS, ARCHITECTURE, AGENTS, STRATEGIES, RISK_MANAGEMENT, BACKTESTING, PAPER_TRADING, MARKET_FUSION, RESEARCH_HYPOTHESES e DATA_SOURCE_REGISTRY. A organização em incrementos e os detalhes adicionais são propostas de execução, não alegações de funcionalidades existentes.

- https://github.com/Tauser/Quantcore/tree/452a0f29e1f935ff7be3a9b37b6673441a15e07e/docs
- https://github.com/Tauser/Quantcore/blob/452a0f29e1f935ff7be3a9b37b6673441a15e07e/AGENTS.md
- https://github.com/Tauser/Quantcore/blob/452a0f29e1f935ff7be3a9b37b6673441a15e07e/SESSION_HANDOFF.md

O DATA_SOURCE_REGISTRY do projeto é a fonte de candidatos, não aprovação de disponibilidade ou licença. Prioridades: Binance; depois Bybit/OKX/Deribit conforme cobertura; Mempool.space/Bitcoin Core; FRED/ALFRED, BLS e releases oficiais; CoinGecko/DefiLlama para agregados, CoinGlass/Glassnode/CryptoQuant apenas quando acesso e metodologia forem qualificados; GDELT e comunicados oficiais/RSS licenciados para notícias. Não presumir que todos sejam gratuitos nem que o acesso continue disponível. Verificar docs oficiais atuais no momento de implementar, registrar URL/data/quotas/termos por dataset. Não contratar sem autorização. Usar template de fonte.
