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

## Tendência, momentum, volatilidade e volume

Os 44 indicadores estão registrados em `quantcore.quantitative.indicators.REGISTRY`.
O catálogo versiona fórmula, parâmetros padrão e componentes. A janela
compartilha a política de disponibilidade, lacunas, replay e capacidade
descrita acima. Valores percentuais usam `%`, razões e direção usam `1`,
preços usam a unidade da série e volumes exigem a unidade de base explícita.
As janelas e fórmulas da entrega constam também no código de cada família.

| Tendência | Padrão e inicialização v1 |
| --- | --- |
| ADX, +DI, −DI | 14. Suaviza TR e movimentos direcionais de Wilder. ADX começa após 14 DX definidos, a partir de 28 candles. TR ou movimento total nulo impede DX. |
| Supertrend | 10, multiplicador 3. As bandas combinam ponto médio da barra e ATR de Wilder. Inicia pela banda superior após 11 candles. Cruzamento estrito muda a direção. |
| Ichimoku | 9/26/52. Tenkan, Kijun e Senkou B são pontos médios das faixas correspondentes. Senkou A é a média de Tenkan e Kijun. São publicados após 52 candles com o fechamento de origem do Chikou. |
| Parabolic SAR | Passo 0,02, teto 0,2. Semente a partir de dois candles. Projeta o SAR na direção do extremo, limita pelos extremos dos dois candles anteriores e inverte no toque. |
| Aroon | 14. Calcula `100 × (p−idade)/p` de máxima e mínima em 15 candles. Empates usam a ocorrência mais recente. |

Os componentes de Ichimoku ficam no instante em que foram calculados. A
projeção convencional de +26 barras para a nuvem e −26 para o Chikou é de
visualização. Ao armazenar uma projeção, mantenha seu carimbo original de
disponibilidade para decisões point-in-time.

| Momentum | Padrão, janela e cálculo v1 |
| --- | --- |
| RSI | 14. `100 × ganho médio / (ganho médio + perda média)`. Sementes por SMA dos primeiros 14 retornos em preço e recorrência Wilder após 15 candles. |
| Stochastic | 14/3. %K rápido posiciona o fechamento entre a mínima e a máxima da janela. %D é a SMA dos três %K, disponível com 16 candles. |
| Stoch RSI | 14/14/3. Normaliza o RSI na faixa dos 14 RSIs e suaviza %K com SMA de 3 em %D. Avalia a partir de 30 candles. |
| ROC e Momentum | 12 e 10. Comparam o fechamento com o de `p` barras atrás por retorno percentual ou diferença de preço. Requerem `p+1`. |
| MFI | 14. Fluxo positivo dividido pelo fluxo absoluto total, vezes 100. Classifica direção pela variação do preço típico e pondera por volume base. Requer 15 candles. |
| CCI | 20. Divide a diferença entre preço típico atual e sua média por 0,015 vezes o desvio absoluto médio. |
| Williams %R | 14. %K rápido menos 100. |
| TRIX | 15. Variação percentual em uma barra da terceira EMA com sementes SMA. Requer `3p−1` candles. |

O preço típico é `(H+L+C)/3`. MFI e CCI mantêm esse intermediário racional
até o resultado final. RSI, Stochastic, Stoch RSI, MFI, CCI e Williams %R
abstêm quando o denominador aplicável é zero.

| Volatilidade | Padrão, janela e cálculo v1 |
| --- | --- |
| TR, ATR, ATR% | TR inclui o fechamento anterior na faixa de preço. ATR usa Wilder, com semente SMA de 14 TR em 15 candles. ATR% divide ATR pelo último fechamento e multiplica por 100. |
| Bollinger, bandwidth, %B e std móvel | 20, multiplicador 2 para Bollinger. Usam desvio padrão populacional dos fechamentos. Bandwidth é `100 × largura/média`. %B é a fração da posição entre as bandas e fica indefinido em largura zero. |
| Keltner e Donchian | Keltner usa EMA20 ± 2 × ATR10. Donchian usa máxima, mínima e ponto médio de 20 barras. |
| Volatilidade histórica e realizada | 20 log-retornos, 21 candles. Histórica é desvio amostral. Realizada é raiz da média dos quadrados. Ambas multiplicam por `sqrt(periods_per_year)`. |

A anualização exige `periods_per_year` explícito mesmo para a cadência de
um minuto. Exemplos de convenção são 525.600 para um ano de 365 dias de
mercado contínuo a cada minuto e 252 para uma série diária com 252
sessões anuais. Calendário e cadência fazem parte da interpretação.

| Volume | Padrão, janela e cálculo v1 |
| --- | --- |
| OBV e VPT | Semente zero. OBV soma volume com o sinal da variação do fechamento. VPT soma volume vezes retorno fracionário. |
| Volume SMA/EMA e RVOL | 20. SMA e EMA com semente SMA. RVOL compara o volume atual à média dos 20 anteriores. |
| VWAP móvel, de sessão e ancorado | Móvel usa 20 candles. Sessão exige cobertura desde 00:00 UTC. Ancorado exige abertura em segundos UTC de Unix, fornecida pelo chamador. |
| CMF e A/D | Fluxo de volume multiplica volume base pela posição assinada do fechamento dentro da barra. Barra sem faixa contribui zero. CMF divide a soma de 20 barras pelo volume base. A/D acumula desde a primeira barra. |
| Chaikin Oscillator | Diferença EMA3 − EMA10 de A/D, com sementes SMA. |

VWAP de candles divide giro publicado em cotação pelo volume base do
mesmo conjunto de candles. O giro precisa ser compatível com a faixa
publicada de cada barra. A configuração `approximate=1` usa preço típico
ponderado por volume e explicita a aproximação. Ausência de giro no modo
exato ou de cobertura desde a âncora produz `insufficient`. Denominadores
nulos produzem `domain`. VWAP calculado diretamente sobre trades fica
no escopo da F2.3. [Auditoria do catálogo](reviews/phase2.2-technical-indicators.md)

## Fluxo observado de trades v1

`quantcore.quantitative.orderflow_trades.trade_flow` calcula métricas de
uma única população de negócios, com janela semiaberta de execução e corte
de disponibilidade. O lado agressor vem do indicador buyer-is-maker.
Volume é quantidade base e nocional é preço vezes quantidade base em
cotação. Delta é compra menos venda, por unidade. Delta percentual divide
o delta base pelo volume base total observado. Frequência divide a contagem
de registros pelo trecho decorrido da janela, em segundos. A razão
compra/venda usa volumes base. O VWAP de trades divide o nocional observado
pelo volume base. Tamanho médio, mediana e percentis R7 p25/p75/p95
referem-se à quantidade base por registro. A distribuição lista a
frequência observada de cada tamanho distinto. Resultados carregam versão,
revisão, corte, população, lacunas internas, conflitos e qualidade RPI.

Uma janela anterior ao fim solicitado é provisória. Uma janela fechada
pode ganhar revisão quando chegar evidência tardia. Revisões preservam o
corte anterior. Janela vazia ou conflito visível gera métricas ausentes.
Com observações válidas, razões sem denominador são nulas. As métricas
de cobertura descrevem a amostra fornecida. O chamador verifica lacunas,
pendências e quarentena da fonte para uso confirmatório.
[Validação do recorte](reviews/phase2.3-trade-flow.md)

### CVD e perfil de volume

O CVD soma volume base e nocional com sinal positivo para agressão de
compra e negativo para venda. Inicia na abertura da janela fornecida.
Quando configurada, a cadência de reset se ancora nessa origem. O ponto
carrega a maior disponibilidade já incluída no segmento. Janelas sem
negócios deixam a sequência vazia. A cobertura observada e a revisão
propagam lacunas e conflitos.

O perfil divide a grade de preços em bins de múltiplos de tick,
ancorados em zero, com limites inferiores inclusivos e superiores
exclusivos. Cada bin soma base, cotação e deltas observados. O POC
seleciona o bin de maior volume base. Para atingir a área de valor
(70% por padrão), a expansão escolhe o próximo bin ocupado de maior
volume, começando no POC. Empates favorecem o menor preço. VAL é o limite
inferior e VAH o superior exclusivo. Lacunas não recebem volume; preço
fora do tick informado invalida o perfil.

### Book qualificado, OFI e execução hipotética

O replay preserva instrumento, geração, predecessor, recibos e limites
de preço do snapshot. Uma view é elegível após seu próprio recibo e os
da cadeia aplicada até ela. O cálculo verifica idade, lados visíveis
e ausência de cruzamento. Preços usam cotação por unidade base,
quantidades usam base e notionais usam cotação.

- Mid é a média do bid e ask. Spread é ask menos bid, relativo ao mid
  em razão ou bps. Microprice pondera cada melhor preço pelo tamanho
  da fila oposta.
- Profundidade top-N e por faixa de bps mede volume base e nocional
  de cada lado. A cobertura informa se a solicitação cabe na faixa
  conhecida. Imbalance é `(bid − ask)/(bid + ask)` sobre volumes top-N.
  A variante pondera por distância ao mid com peso linear no raio
  igual à maior distância top-N mais o spread. HHI soma os quadrados
  das participações de volume em cada lado.
- Mudanças por nível são quantidades líquidas visíveis. OFI usa
  `I(b₁≥b₀)qᵇ₁ − I(b₁≤b₀)qᵇ₀ − I(a₁≤a₀)qᵃ₁ + I(a₁≥a₀)qᵃ₀`,
  com os melhores preços, suas filas e predecessor comprovado. A
  frequência usa o intervalo entre recebimentos. Variações de mid,
  spread e imbalance e o delta de trades podem ser apresentados lado
  a lado com instrumento, janela e corte comuns. A relação é descritiva.
  [Cont, Kukanov e Stoikov](https://arxiv.org/abs/1011.6402)
- A estimativa de execução percorre a fila oposta disponível por preço,
  reporta saldo, VWAP e pior preço da parcela hipoteticamente preenchida.
  Slippage é a diferença adversa para a melhor cotação em bps. O impacto
  estático usa distância adversa ao mid. Ambos usam o snapshot visível,
  sem pressupor reposição ou execução real.

[Gate integrado da F2.3](reviews/phase2.3-orderflow.md)

Comparar lotes e atualizações incrementais a referências independentes. Usar igualdade quando o cálculo contratual for exato e tolerância declarada quando houver aproximação. Testar janelas mínimas, série constante, dados ausentes, valores extremos e concordância entre lote e incremental. Preservar versão da fórmula, parâmetros e janela de dados em cada resultado reproduzível.

A Fase 3 usará resultados validados para regimes, tendência, mudanças de volatilidade, suportes e resistências, rompimentos, anomalias de volume, correlação, rotação de capital, dominância, liquidez, desequilíbrio do book e análise multi-timeframe. Alinhar séries por disponibilidade e usar observações finalizadas quando a regra exigir. Relatar a cobertura quando algum insumo necessário faltar.

Modelos de aprendizado de máquina, quando justificados, exigem versão das features, baseline, validação temporal, auditoria de leakage e evidência fora da amostra.

## Métricas de derivativos F2.4

O catálogo v1 em `quantcore.quantitative.derivatives_registry.REGISTRY`
registra fórmulas, unidades, cobertura e funções. Os métodos recebem
observações qualificadas e referências. O chamador garante conjunto
completo de revisões para o corte, janela e fonte. A leitura
`SQLiteFuturesStore.audit_series_as_of` expõe as variantes duráveis por
série para diagnosticar conflitos antes do cálculo.

| Família | Semântica e fórmulas |
| --- | --- |
| OI | Quantidade base, valor quote publicado quando existente, delta absoluto e relativo, acumulado desde a primeira amostra, média, Z-score e percentil R7. Nocional derivado multiplica quantidade base por preço mark/index anterior, com tolerância explícita. Volume/OI divide volume quote pelo nocional quote. |
| Funding | Anunciado e aplicado são populações separadas. Delta, média, desvio populacional, Z-score, percentil e persistência de sinal usam a série selecionada. Soma de taxas é disponível somente para aplicado. O pareamento exige mesmo instrumento e instante efetivo, com anúncio conhecido antes da liquidação. |
| Anualização | Taxa vezes duração do ano dividida pelo intervalo fornecido para cada evento. É estimativa simples baseada em hipótese declarada. |
| Basis | Diferença entre preços de unidades e instrumento compatíveis. Percentual e bps dividem pelo segundo preço. O segundo evento deve anteceder ou coincidir com o primeiro, dentro da tolerância e com ambos os recibos até o corte. Séries de basis oferecem média, desvio, mudança, Z-score e percentil. |
| Long/short | Cada série mantém população e período. Razão, mudança, média, Z-score, percentil e diferença de frações usam valores publicados. Comparação de populações exige mesmo instrumento, período, evento e corte. |
| Liquidações | Contagem observada, quantidades original, último fill e acumulada por lado, nocional derivado e distribuição por preço médio. Intensidade divide a contagem observada pela duração. A razão com volume exige instrumento, janela e corte compatíveis. Cobertura é amostral. |
| Relações | Pares explícitos e ordenados, com tolerância e sem junção para frente. Covariância populacional e Pearson usam valores disponíveis. Séries compatíveis acrescentam retornos de extremos, diferença e razão dos valores finais. |

Resultados indefinidos ficam ausentes e conflitos visíveis são rejeitados.
A classe `DerivativesReplay` demonstra paridade incremental e lote para
OI, funding e ratios com capacidade limitada e cortes monotônicos.
Snapshots reais e limites de leitura estão na
[auditoria F2.4](reviews/phase2.4-market-smoke.md).
