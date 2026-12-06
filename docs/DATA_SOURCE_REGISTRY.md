# Registro de fontes candidatas

Triagem documental de 2026-11-30 para planejamento. Prioridade para dados públicos
gratuitos com cobertura adequada. A aprovação será por dataset e endpoint.
Custos, quotas, histórico, latência e direitos de uso ficam pendentes de validação
onde não houver evidência suficiente. Nenhuma integração foi testada nesta entrega.

| Fonte e referência oficial | Cobertura, granularidade e histórico a verificar | Acesso, latência, limitações e alternativa |
| --- | --- | --- |
| Binance — [Spot API](https://developers.binance.com/en/docs/products/spot/rest-api) | OHLCV spot por barra primeiro. Depois trades, book e métricas de derivativos por mercado. Medir retenção e disponibilidade de replay. | Market data pública como ponto de partida. Verificar limites, permissões regionais, atraso REST/stream e direitos de armazenamento e redistribuição. Alternativa: Bybit ou OKX, com cobertura independente. |
| Bybit — [V5](https://bybit-exchange.github.io/docs/v5/intro) | Spot, futuros, perpétuos e opções. Verificar trades, profundidade e retenção por instrumento. | Avaliar endpoints públicos, quotas, cadência e direitos por região. Alternativa: Binance, OKX ou Deribit, conforme o instrumento. |
| OKX — [API v5](https://my.okx.com/docs-v5/agent_en/) | **Qualificado na F3.4 só para velas Spot 1m–30m** ([ADR 0009](adr/0009-segunda-venue-okx.md)): `market/candles` e `market/history-candles`, flag `confirm`, grade UTC. Swaps, futuros, opções, trades e book não qualificados. | Uso pessoal e não comercial, sem redistribuição (OKX API Agreement, seção 9.4). Limite por IP; adaptador a 0,2 s entre requisições. Relógio não qualificado: `research_only`. Alternativa: Binance, Bybit ou Deribit. |
| Deribit — [API](https://docs.deribit.com/) | Opções e futuros, vencimentos, trades e book. Verificar histórico de expirados e resolução. | Avaliar endpoints públicos, políticas da API e latência de stream e histórico. Alternativa: Bybit ou OKX, respeitando universos distintos. |
| NYSE — [Holidays & Trading Hours](https://www.nyse.com/trade/hours-calendars) | **Qualificado na F3.5** ([ADR 0010](adr/0010-calendarios-e-fusos.md)): sessão principal 9:30–16:00 ET, feriados e fechamentos às 13:00 de 2026–2028. | Página pública; datas copiadas com o texto original e conferidas por `scripts/verify_calendar_sources.py`. `known_at` = leitura (2026-12-06). Alternativa: nenhuma qualificada. |
| JPX — [Market Holidays](https://www.jpx.co.jp/english/corporate/about-jpx/calendar/) e [Trading Hours](https://www.jpx.co.jp/english/equities/trading/domestic/01.html) | **Qualificado na F3.5** ([ADR 0010](adr/0010-calendarios-e-fusos.md)): TSE manhã 9:00–11:30 e tarde 12:30–15:30, feriados 2026–2027. | Páginas públicas; mesma verificação. Alternativa: nenhuma qualificada. |
| LSE — [Business days](https://www.londonstockexchange.com/equities-trading/business-days) | Não qualificada: a página lista feriados, mas não o horário de pregão (documento XLSX separado; LSE 24 anunciado para 2026). | Reavaliar com o documento de parâmetros oficial. |
| Mempool.space — [REST](https://mempool.space/docs/api/rest) | Blocos, altura, taxas, estatísticas e mempool. Verificar resolução e disponibilidade de snapshots históricos. | REST público com rate limits. Medir atualização e validar direitos de uso. Mempool observado depende do nó. Alternativa: Bitcoin Core. |
| Bitcoin Core — [RPC](https://bitcoincore.org/en/doc/) | Cadeia por bloco, transações e mempool local. Cobertura depende da configuração e da captura contínua do mempool. | Avaliar custo de armazenamento, operação, sincronização e indexação. Verificar termos do software e uso dos dados. Alternativa: Mempool.space. |
| FRED e ALFRED — [API](https://fred.stlouisfed.org/docs/api/fred/overview.html) | Séries macro, yields e séries de mercado quando disponíveis. Verificar frequência, vintages, histórico e precisão do horário de cada release. | Verificar chave, quotas, atraso de publicação e licenças por série, sobretudo índices de terceiros. Alternativas: emissor oficial, BLS e fontes dos índices, conforme cobertura. |
| BLS — [Public Data API](https://www.bls.gov/developers/) | Inflação e emprego nos EUA. Verificar frequência, histórico, calendário e revisões por série. | Verificar limites de acesso, atraso em relação aos releases e termos aplicáveis. Alternativa: FRED/ALFRED para séries equivalentes e vintages disponíveis. |
| CoinGecko — [API](https://www.coingecko.com/en/api) | Preços agregados, capitalização e volumes. Verificar granularidade e histórico por ativo e plano. | Avaliar acesso público, quotas, atualização, atribuição e licenças. Alternativa: feeds de exchanges para dados de venue específico. |
| CoinGlass — [Endpoints](https://docs.coinglass.com/reference/endpoint-overview) | Derivativos agregados, liquidações, mapas estimados e ETFs. Verificar granularidade, histórico e metodologia por endpoint. | Verificar chave, custo, atraso e direitos por plano. Validar cobertura das exchanges e metodologia antes do uso. Alternativas: feeds públicos e divulgações oficiais de ETFs. |
| Glassnode — [Documentação](https://docs.glassnode.com/) | MVRV, SOPR, NUPL, Realized Price, HODL Waves e métricas de entidades candidatas. Verificar disponibilidade e versões por métrica. | Avaliar acesso, custo, licença, frequência, revisões e histórico. Alternativas: CryptoQuant ou cálculo próprio quando o dado bruto e a metodologia forem suficientes. |
| CryptoQuant — [Data API](https://userguide.cryptoquant.com/api) | Fluxos de mineradores e exchanges, reservas e métricas on-chain. Verificar resolução, rótulos, histórico e revisões. | Avaliar autenticação, custo, latência e licença por métrica. Alternativas: Glassnode ou dados da cadeia com atribuição documentada. |
| DefiLlama — [API](https://api-docs.defillama.com/) | Stablecoins, protocolos e séries agregadas por cadeia. Verificar séries, granularidade e profundidade histórica por endpoint. | Comparar acesso público e por plano, atraso, direitos e metodologia. Alternativa: dados da cadeia e divulgações dos emissores, quando equivalentes. |
| GDELT — [Dados](https://gdeltproject.org/data.html) | Notícias e eventos codificados para triagem geopolítica. Verificar idiomas, resolução, versões, histórico e qualidade. | Priorizar arquivos públicos. Verificar atraso de indexação, custos de consulta e direitos do conteúdo original. Alternativas: releases oficiais e feeds licenciados. |
| Provedores de notícias — [NewsAPI](https://newsapi.org/docs) como candidato | Manchetes e metadados. Validar histórico, idiomas, timestamps, correções e cobertura de eventos. | Verificar custo, atraso e direitos de retenção, extração e redistribuição. Alternativas: RSS e comunicados de reguladores, bolsas, emissores e protocolos. |

## Evidência antes da adoção

Registrar versão e URL oficiais, mercados e unidades, cobertura de ativos e
horários, cadência, histórico efetivo, timestamps e vintages. Medir atraso,
gaps e revisões com amostra real quando a fase autorizar a integração.
Registrar quotas, custos totais, licenças, exigência de atribuição e
permissões de armazenamento e redistribuição. Definir a alternativa, sua
equivalência e como a falta da fonte afeta a decisão. Contratação paga
exige autorização. Para DXY, índices, ouro e petróleo, identificar série
primária ou proxy, explicitar a diferença e verificar direitos específicos.
