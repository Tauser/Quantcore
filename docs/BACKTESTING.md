# Backtesting e otimização

## Simulação histórica planejada

Ordenar eventos pela disponibilidade para o simulador, com critério de desempate reproduzível. Uma decisão usa apenas observações disponíveis naquele instante. Registrar versões de estratégia e risco, parâmetros, janela, conjunto de dados, universo, política de execução, custos, benchmark e semente quando houver aleatoriedade.

Modelar taxas, spread, slippage, latência, liquidez, falta de execução e preenchimentos parciais quando sustentados pela resolução dos dados. Quando a sequência intrabar for desconhecida, usar política declarada e registrar a ambiguidade. Medir sensibilidade a hipóteses de custos e liquidez.

## Validação temporal planejada

- Preservar cronologia entre treinamento, seleção e teste. Verificar look-ahead, survivorship bias, vazamento entre janelas e viés de seleção do universo.
- Congelar regras, parâmetros e benchmarks antes da avaliação final fora da amostra. Aplicar walk-forward para decisões de otimização.
- Comparar Grid Search, Random Search e otimização bayesiana com orçamento de busca, análise de sensibilidade, estabilidade, penalização de complexidade e controle de múltiplos testes.
- A revisão de uma estratégia considera robustez, custos, cobertura, estabilidade e hipóteses de execução. Retorno histórico isolado é insuficiente para aprovação.

## Métricas planejadas

Registrar retorno líquido, taxa de acerto, Profit Factor, Expectancy, Sharpe, Sortino, Calmar, Maximum Drawdown, retorno ajustado ao risco, MAE e MFE, quando aplicáveis. Indicar janela, frequência, unidades e tamanho da amostra. Relatar intervalos de confiança sob método declarado e desagregar por regime, ativo e timeframe quando houver suporte amostral. Explicitar métricas indefinidas.

Testes de aceite devem demonstrar reprodução do mesmo experimento, contabilização de custos, impedimento de decisão com dados futuros e comportamento determinístico para execuções parciais ou ausentes sob a política escolhida.
