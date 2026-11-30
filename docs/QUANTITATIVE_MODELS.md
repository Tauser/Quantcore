# Modelos quantitativos

A F2.1 fornece as estatísticas fundamentais e a janela incremental por
intervalo fixo. Cada indicador deve declarar fórmula de referência, entradas,
parâmetros, janela, inicialização, arredondamento e política de dados ausentes.

## Métricas fundamentais v1

O registro `quantcore.quantitative.metrics.REGISTRY` identifica o método e a
versão, a fórmula, as entradas, os parâmetros, a unidade e o mínimo da
amostra. Use `calculate` sobre observações completas e alinhadas ou
`RollingWindow.advance` para aplicar as regras de qualidade e cobertura.

| Família | Fórmulas v1 e domínio |
| --- | --- |
| Agregação | Soma, média aritmética e média ponderada por pesos não negativos com soma positiva. Usam todos os pontos. |
| Ordem | Mínimo, máximo, mediana e percentil R7. Com observações ordenadas, interpola na posição de base zero `(n−1) × p/100`. O percentil é explícito entre 0 e 100. A mediana usa 50. |
| Dispersão | Variância divide a soma dos desvios quadrados por `n` ou `n−1`. Desvio padrão usa a raiz correspondente. Z-score padroniza o último valor pelo desvio padrão populacional e exige variância positiva. |
| Retorno | Retorno simples e logarítmico usam os últimos dois preços positivos da janela, com `final/inicial − 1` e `ln(final/inicial)`. O acumulado usa primeiro e último preços da janela completa e exige todos os preços positivos. |
| Associação | Covariância divide a soma dos produtos de desvios por `n` ou `n−1`. Pearson divide esse numerador pelo produto das normas centradas e exige duas séries não constantes. Spearman aplica Pearson aos ranks médios em caso de empate. |

As divisões amostrais exigem dois pontos. As unidades são a da série
principal, seu quadrado na variância, o produto na covariância e `1` para
retornos, Z-score e correlações. Decimais finitos de entrada aceitam até 256
dígitos no coeficiente e expoente ajustado entre −4096 e 4096 para
valores não nulos. Intermediários racionais são exatos. Expansões finitas
preservam todos os dígitos. Decimais periódicos, raízes irracionais e
logaritmos usam 50 dígitos significativos com arredondamento half-even.
Raízes e logaritmos usam dígitos de guarda. Os testes comparam as
aproximações a referências numéricas com tolerância declarada.
[Percentil R7](https://itl.nist.gov/div898/software/dataplot/refman2/auxillar/percenti.htm) ·
[Spearman](https://www.itl.nist.gov/div898/software/dataplot/refman1/auxillar/rankcorr.htm)

A janela é `(window_start, window_end]` sobre fechamentos ordenados em UTC e
retém no máximo o tamanho configurado. Pares exigem o mesmo instante de
fechamento. A mínima amostra é explícita. Antes dela, dados contíguos
resultam em `warm_up`. Lacunas, conflitos, insuficiência, erro de domínio e
indisponibilidade no corte retornam valor ausente. A qualidade de conflito só
se aplica depois da disponibilidade do registro correspondente. Atraso de
chegada é tolerado pela disponibilidade. Inserção fora da ordem e revisão
da última posição exigem replay a partir de uma série previamente
qualificada. Reenviar a mesma última posição é idempotente. Os cortes são
monotônicos e a cobertura depende da primeira posição com evidência visível.
Lote usa a mesma sequência de atualizações e cortes do fluxo incremental.

## Indicadores técnicos v1 disponíveis

`quantcore.quantitative.indicators.REGISTRY` registra fórmula, versão,
parâmetros padrão e componentes. O motor consome fechamentos qualificados de
uma série e devolve componentes na unidade de preço dessa série.

| Indicador | Padrão | Inicialização e primeiro resultado |
| --- | --- | --- |
| SMA | 20 | Média aritmética dos últimos `p` fechamentos. Requer `p`. |
| WMA | 20 | Pesos lineares de 1 a `p`, na ordem das observações. Requer `p`. |
| EMA | 20 | Semente SMA de `p`, seguida de `EMA + 2/(p+1) × (preço − EMA)`. Requer `p`. |
| RMA | 14 | Semente SMA de `p`, com fator de Wilder `1/p`. Requer `p`. |
| DEMA | 20 | `2 EMA₁ − EMA₂`, com semente SMA em cada estágio. Requer `2p−1`. |
| TEMA | 20 | `3 EMA₁ − 3 EMA₂ + EMA₃`, com semente SMA em cada estágio. Requer `3p−2`. |
| HMA | 20 | WMA sobre `2 WMA(max(1, ⌊p/2⌋)) − WMA(p)`, com janela final `⌊√p⌋`. Requer `p + ⌊√p⌋ − 1`. |
| MACD | 12/26/9 | Diferença entre as EMAs rápida e lenta, EMA dessa diferença e histograma. Requer `lento + sinal − 1` para entregar os três componentes juntos. |

SMA e WMA reutilizam as fórmulas da F2.1. As recorrências operam com Decimal
de 50 dígitos significativos, half-even. O teste manual admite desvio
absoluto de `1e-46` em seus exemplos. A inicialização depende do início do
segmento. As convenções estão versionadas pelo QuantCore.
[Catálogo TA-Lib](https://ta-lib.org/functions/)

`IndicatorWindow.advance` recebe candles em cadência fixa, com abertura,
fechamento e disponibilidade que respeitam o corte. Uma lacuna entre candles
visíveis retorna `gap` na primeira posição seguinte e inicia outro segmento
de aquecimento. Candles indisponíveis retornam `unavailable` sem valores
e referências. O motor só guarda candles disponíveis. Um retry idêntico é
idempotente. Revisões e chegadas fora da ordem exigem replay.

O lote passa as mesmas atualizações e os mesmos cortes à janela. O método v1
recalcula o prefixo para preservar as sementes. O histórico usa até 4.096
candles por segmento por padrão. Ao atingir o limite, o chamador recebe um
erro explícito e pode selecionar outra capacidade ou outro segmento.
[Validação do recorte](reviews/phase2.2-moving-averages.md)

## Catálogo previsto da F2.2

O catálogo completo e suas dependências constam no
[planejamento da F2.2](roadmap/prompts/02.2-technical-indicators.md).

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
