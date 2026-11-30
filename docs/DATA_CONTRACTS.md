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

Na Fase 1, o adaptador convertirá símbolos e semântica temporal da fonte. Persistência deverá tratar reenvios e conflitos explicitamente e evitar que um dado parcial substitua uma versão final de forma silenciosa. Trades, order book e métricas de derivativos exigirão contratos próprios.
