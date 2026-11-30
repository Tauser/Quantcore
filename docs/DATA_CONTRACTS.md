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

## OHLCV v2 — streaming Binance Spot

A Fase 1.2 usa `schema_version = "2"` onde registra a cronologia de processamento.
Mantém os campos, a chave lógica, Decimal exato e a janela semiaberta do v1.
O SQLite v2 lê ambas as versões. A migração transacional mantém os JSON
existentes. `read_series(..., start=..., end=..., limit=...)` filtra pela
abertura em `[start, end)`, em ordem crescente, com limite aplicado pelo SQLite.
Use os argumentos de período e limite para consultar séries extensas.

| Campo | Semântica |
| --- | --- |
| `end_time` | Fim exclusivo da janela. O adaptador soma um milissegundo ao fechamento inclusivo da Binance. |
| `event_at` | Horário `E` da exchange no WebSocket. REST v2 registra `null`. No v1, o campo está ausente. |
| `provenance.collected_at` | Horário local de recebimento da mensagem ou da resposta REST, registrado em UTC. |
| `available_at` | Horário local em que a entrega sai da fila para processamento ou em que a página REST está pronta para processamento. Em SQLite, a observação fica visível após o commit. |
| `is_final` | No WebSocket vem exclusivamente de `k.x`. Na recuperação REST, é inferido depois de uma carência de 30 s por padrão, usando o menor relógio observado como base. O REST pode publicar dados com atraso maior. |

O coletor informa `exchange_minus_local_ms` da amostra de `/api/v3/time` e
`latency_ms` como recebimento local menos timestamp do evento. A latência
observada inclui defasagem dos relógios e pode ser negativa. A amostra de
relógio inclui o tempo de trânsito. Os horários persistidos são os observados.

### Reconciliação e cobertura

- Para uma mesma chave, um evento WebSocket anterior ao watermark fica
  atrasado mesmo que chegue depois e se declare final. Replays equivalentes
  são idempotentes. Uma parcial nunca reabre um final.
- Conflitos de valores para o mesmo instante WebSocket ou entre finais da
  mesma origem preservam a observação corrente e registram as duas versões
  em `candle_conflicts`. Um final explícito WebSocket elegível confirma ou
  substitui o final inferido REST. Havendo divergência de valores, a versão
  anterior e a recebida ficam no registro de conflito.
- REST v2 pode recuperar uma parcial WebSocket após a carência, preservando
  o watermark original da exchange. REST v1 conserva as regras históricas ao
  gravar sobre v1. Em uma parcial WebSocket v2, o backfill legado aguarda a
  confirmação explícita ou a recuperação REST v2.
- A assinatura precede a primeira consulta de recuperação. A escrita
  WebSocket continua durante as consultas REST. O progresso por série e
  as lacunas são duráveis. A supervisão repete lacunas em páginas limitadas e
  continua escaneando janelas novas. Ausência de publicação pela fonte deixa
  a lacuna pendente. A recuperação recompõe finais e não restitui parciais.

O contrato corrente preserva volume base OHLCV. Quote asset volume, quantidade
de trades, volumes taker buy base e quote, IDs do primeiro e do último trade
WebSocket e campos reservados ficam fora da persistência. Uma extensão futura
de microestrutura deve versionar unidades, contagens, IDs de origem e
disponibilidade, com testes de reconciliação antes do primeiro consumidor.
[ADR 0003](adr/0003-binance-spot-streaming.md)

## Requisitos para contratos futuros

Os campos abaixo descrevem as necessidades dos novos motores. OHLCV v1 registra
a fundação REST e OHLCV v2 registra a cronologia da coleta contínua. Novos esquemas serão versionados conforme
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
