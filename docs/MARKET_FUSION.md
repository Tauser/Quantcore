# Market Fusion Engine

Especificação planejada do [MI-09](REQUIREMENTS.md#inteligência-multidimensional-planejada).
A implementação depende de evidências rastreáveis dos motores especializados.

## Entradas e combinação

- Fixar um instante de decisão, universo de ativos, mercado, horizonte e versão
  da metodologia. Consumir somente versões elegíveis no corte point-in-time.
- Validar unidades, atualidade, cobertura, identidade e natureza das evidências.
  Registrar lacunas, atrasos, dados descartados e seus motivos.
- Agrupar sinais por origem, conjunto de observações e fator econômico. Identificar
  republicações, proxies do mesmo fator e dependências entre fontes. Medir
  dependências em janelas de desenvolvimento e verificar sua estabilidade fora
  da amostra. Limitar contribuição por família e registrar regras e pesos.
- Preservar evidências favoráveis, desfavoráveis e contradições por fonte. Verificar
  diferenças de janela, atraso, instrumento e metodologia antes de combinar.
  Conflitos materiais permanecem visíveis e podem impedir um ranking acionável.

## Saída

Por ativo, mercado e horizonte, publicar cenários, regimes, referências das
evidências, contradições e dimensões de risco, incluindo risco de mercado,
liquidez, eventos e qualidade das fontes. Incluir fragilidade de liquidez,
incerteza, dados ausentes, validade e condições de invalidação. O ranking
compara oportunidades elegíveis com cobertura e horizonte comparáveis.
Uma decisão de não operar registra os motivos, incluindo cobertura
insuficiente, dado vencido, conflito material ou limite de risco.

Scores são ordinais ou índices conforme a metodologia declarada. Qualquer
probabilidade publicada exige calibração e avaliação fora da amostra. O
[Event Study](RESEARCH_HYPOTHESES.md) pode fundamentar futuras regras versionadas.

## Aceite planejado

Demonstrar replay determinístico, invariância à duplicação da mesma evidência,
tratamento de correlação entre proxies, contradição rastreável e abstenção
por insumo ausente ou vencido. Demonstrar que revisões posteriores não alteram
o resultado de um corte histórico. Documentar limiares, sensibilidade e cobertura.

## Metodologia v1 implementada (F3.6)

Código em `quantcore.intelligence.fusion`, `fusion_rules` e `fusion_dependence`.
Regras, limiares, testes, revisão e smoke estão no
[checkpoint 03.6](reviews/phase3.6-market-fusion.md).

- **Fatores de direção**: `price_trend`, `price_reversal`, `order_flow` e
  `book_imbalance`, com pesos iguais. Derivativos, anomalias, cross-venue e sessão
  entram como risco ou contexto.
- **Risco**: dimensões `market`, `liquidity`, `event` e `quality`, cada uma `low`,
  `elevated`, `high` ou `unknown`. A partir de `high`, a avaliação se abstém.
- **Dupla contagem**:
  - republicação exata é ignorada;
  - vale a versão mais recente até o corte;
  - evidências da mesma população de observações formam um cluster com um voto;
  - variantes de parâmetro contam uma vez;
  - ranking exige pelo menos dois fatores com leitura e duas populações
    independentes.
- **Ranking**: só entre elegíveis com o mesmo horizonte e cobertura dentro de
  0,25. O índice em `[-100, 100]` é ordinal.
- **Limite conhecido**: o contrato de evidência não tem tempo de conhecimento. A
  garantia point-in-time supõe stores append-only por `as_of`.
