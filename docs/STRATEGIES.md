# Estratégias e sinais

O motor planejado para a Fase 4 avalia dados disponíveis no instante de decisão com estratégia e parâmetros versionados. A saída pode indicar sinal, condições insuficientes ou dados inadequados. Cada estratégia declara o universo, as janelas, pré-condições, regras de geração e invalidação.

## Catálogo candidato

- Trend Following, Breakout, Mean Reversion e Momentum.
- Volume Spike, Volatility Squeeze, Liquidity Sweep e Divergence.
- Market Rotation e Multi-Timeframe Confirmation.

## Contrato planejado

Um sinal inclui identificador, ativo, exchange, timeframe e momento da decisão em UTC. Registra estratégia e versão, conjunto de parâmetros, direção, condições satisfeitas, evidências, score técnico, regra de invalidação, referências simuladas de entrada e saída, risco estimado, validade temporal e qualidade dos dados. Os campos de evidência devem permitir identificar as observações usadas.

Testar que as mesmas entradas disponíveis produzem a mesma decisão para uma versão fixa, que os limites de validade se comportam como especificado e que dado atrasado, insuficiente ou invalidado pode impedir a emissão de sinal. A relação com risco e execução simulada será validada em fases próprias.
