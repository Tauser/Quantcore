# Modelos quantitativos

O motor quantitativo é planejado para a Fase 2. Cada indicador deve declarar fórmula de referência, entradas, parâmetros, janela, inicialização, arredondamento quando aplicável e política para dados ausentes. Séries em warm-up devem identificar observações insuficientes. Indicar erro de domínio ou indisponibilidade quando a fórmula não admite uma observação, como divisão por zero.

| Família | Catálogo planejado |
| --- | --- |
| Médias e tendência | SMA, EMA, MACD, ADX, Supertrend e Ichimoku. |
| Osciladores e momento | RSI, ROC, Stochastic RSI e MFI. |
| Volume | VWAP, OBV e volume relativo. |
| Volatilidade e dispersão | ATR, Bollinger Bands, Keltner Channels, volatilidade histórica, Z-score e medidas de dispersão. |
| Retornos e relações | Retornos logarítmicos e correlação. |

Comparar lotes e atualizações incrementais a referências independentes. Usar igualdade quando o cálculo contratual for exato e tolerância declarada quando houver aproximação. Testar janelas mínimas, série constante, dados ausentes, valores extremos e concordância entre lote e incremental. Preservar versão da fórmula, parâmetros e janela de dados em cada resultado reproduzível.

A Fase 3 usará resultados validados para regimes, tendência, mudanças de volatilidade, suportes e resistências, rompimentos, anomalias de volume, correlação, rotação de capital, dominância, liquidez, desequilíbrio do book e análise multi-timeframe. Alinhar séries por disponibilidade e usar observações finalizadas quando a regra exigir. Relatar a cobertura quando algum insumo necessário faltar.

Modelos de aprendizado de máquina, quando justificados, exigem versão das features, baseline, validação temporal, auditoria de leakage e evidência fora da amostra.
