# Contratos de dados

## Tempo e valores financeiros

Usar timestamps conscientes de fuso e normalizados para UTC. Em JSON, usar data e hora ISO com `Z` ou deslocamento explícito e até seis casas decimais nos segundos. Intervalos representam janelas semiabertas `[abertura, fim)`. Uma observação no instante de fim pertence à janela seguinte. O tempo de disponibilidade para a decisão deve ser preservado quando houver coleta ou reprodução.

Usar `Decimal` exato para preços e quantidades financeiras. Campos JSON representam esses valores como strings. Em Python, o contrato aceita `Decimal` e strings com gramática decimal ASCII (sinal, fração e expoente opcionais), sem espaços ou separadores. A validação recusa inteiros, floats, booleanos e valores não finitos. A finitude é verificada por `Decimal.is_finite()`, sem conversão para float; valores finitos fora da faixa de float também são preservados. Contratos fundamentais são imutáveis e preservam precisão no ciclo de validação e serialização.

## OHLCV

O módulo `quantcore.domain.ohlcv` define `OHLCVCandle` com `schema_version` igual a `"1"`, `key` do tipo `CandleKey` e `provenance` do tipo `CandleProvenance`.

| Elemento | Regra |
| --- | --- |
| Identidade | `venue` e `market` usam identificadores ASCII em minúsculas. `symbol` usa a forma `BASE/QUOTE` em maiúsculas. Com `timeframe` e `open_time`, compõem a chave lógica. |
| Intervalo | `timeframe` aceita contagem positiva sem zero à esquerda, de até 12 dígitos, com unidade `s`, `m`, `h`, `d` ou `w`, limitada à faixa representável por datetime. É normalizado para a maior unidade exata: `60s` = `1m`, `60m` = `1h`, `24h` = `1d`, `7d` = `1w`. Essas grafias geram a mesma chave. `end_time` é exclusivo e deve coincidir com a abertura mais a duração. Intervalos de calendário exigem contrato próprio. |
| Preços | `open`, `high`, `low` e `close` são positivos e finitos. Máxima e mínima delimitam abertura e fechamento. |
| Volume | `volume` é finito e maior ou igual a zero, na unidade do ativo base para o OHLCV spot inicial. Outros mercados exigem convenção explícita antes da integração. |
| Estado | `is_final` é booleano. Coleta deve ser igual ou posterior à abertura; em barras finais, também igual ou posterior ao fim. Uma parcial atrasada é válida: horário de coleta não transforma automaticamente a barra em final. Consumo em pesquisa e sinais deve considerar fechamento e disponibilidade. |
| Procedência | `source_symbol`, `resource`, `transport` (`rest` ou `websocket`) e `collected_at` em UTC ficam fora da chave lógica. Na ingestão, preservar a origem e os tempos necessários para auditoria. |

Na Fase 1.1, o adaptador REST resolve os símbolos via `exchangeInfo` e converte o
fechamento inclusivo em milissegundos para o fim exclusivo do OHLCV. O marcador
`is_final` é inferido pelo fim da janela em relação ao corte inicial da coleta e
ao horário local de recebimento. O corte é o menor horário entre `/api/v3/time`
e o relógio local e aparece no relatório ao lado do horário retornado pela Binance.
A resposta REST pode ter atraso de publicação.
O SQLite guarda a observação corrente por chave lógica com o JSON exato em
`TEXT`. Reenvios finais idênticos preservam a coleta original. Uma observação
final substitui a parcial e ganha precedência em reenvios subsequentes. Entre
parciais, prevalece a coleta mais recente. Conflitos entre finais ou entre
parciais com o mesmo horário de coleta abortam a transação da página.
Trades, order book e métricas de derivativos exigirão contratos próprios.

## Requisitos para contratos futuros

Os campos abaixo descrevem as necessidades dos novos motores. O contrato OHLCV v1
continua a ser a referência da fundação. Novos esquemas serão versionados conforme
os primeiros consumidores, com testes de compatibilidade e invariantes.

| Grupo | Campos e semântica planejados |
| --- | --- |
| Identidade | Fonte, dataset e versão, ID de origem, instrumento ou entidade, venue, mercado, unidade, janela e revisão. Evidências derivadas referenciam entradas e versão da metodologia. |
| Cronologia | `event_at` representa ocorrência ou instante de referência, `published_at` é o momento de publicação da versão quando conhecido, `collected_at` é o instante real da coleta e `available_at` é quando aquela versão ficou utilizável no contexto da decisão. |
| Disponibilidade | A decisão no instante `t` só consome a versão cujo `available_at <= t`. Em operação, considerar coleta e processamento. Em replay, reconstruir o instante efetivo apenas com evidência temporal contemporânea e premissas registradas. Coleta histórica mantém sua data real. Tempos ausentes ou sem precisão suficiente têm estado explícito e bloqueiam uso confirmatório quando a disponibilidade não pode ser demonstrada. |
| Revisão | Preservar versão original, correções, cancelamentos e horário de disponibilidade de cada versão. Vintages macro, reclassificações de endereços, reorganizações da cadeia e correções de notícias devem poder ser reproduzidos no corte histórico. |
| Natureza | **Observado** vem diretamente da fonte dentro da cobertura declarada. **Estimado** é uma aproximação por modelo ou proxy. **Inferido** é uma interpretação de evidências. **Hipótese** é uma proposição testável com regra de refutação. Dados publicados com metodologia de estimação preservam essa natureza mesmo quando fornecidos por terceiros. |
| Qualidade | Cobertura, lacunas, atraso, unidade, granularidade, método, incerteza, limitações e motivo da ausência. Ausência e valor zero são estados distintos. |
| Eventos | Separar instante previsto, ocorrência e momento conhecido. Para sessões e fechamentos, preservar mercado, timezone de origem, versão de calendário e regra de conversão UTC. Para blocos, identificar hash, altura, estado de confirmação e tempo de primeira observação. |
| Derivativos e liquidações | Identificar tipo, tamanho e moeda do contrato, mark/index, janela e política de agregação. Separar feed observado de mapa estimado, com metodologia, cobertura e limites auditáveis. |

As convenções UTC e Decimal exato continuam aplicáveis. Os testes dos contratos
futuros cobrirão fronteiras temporais, atrasos, revisões, reenvios, indisponibilidade,
unidades e compatibilidade de serialização.
