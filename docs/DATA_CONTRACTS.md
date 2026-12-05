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
O SQLite lê ambas as versões. A migração transacional mantém os JSON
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

O coletor mede o atraso bruto como recebimento local menos timestamp do evento.
Esse valor inclui a defasagem dos relógios e pode ser negativo. Os horários
persistidos são os observados.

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

## Status operacional da coleta Spot

`OperationalStatus` em `quantcore.market_data.operational` é o snapshot tipado
do processo. O coletor publica `binance_stream_metrics` em JSON e conserva o
snapshot mais recente em `last_status`. A identidade de `SeriesStatus` é a
tupla `(venue, market, symbol, timeframe)`.

| Campo ou grupo | Semântica |
| --- | --- |
| `clock.sample` | Timestamps UTC observados da Binance e da recepção local, RTT monocônico da tentativa HTTP bem-sucedida, offset estimado e incerteza. A estimativa é `exchange_at − received_at + RTT/2`. A incerteza é `RTT/2 + 1 ms`, condicionada ao relógio estável durante a medição e ao timestamp ser produzido dentro da requisição. O RTT inclui o trânsito, o servidor e o cliente HTTP, excluindo a espera pelo rate limiter e tentativas anteriores. |
| `clock.health` | `healthy`, `degraded` ou `inconsistent`. Os valores padrão são sondagem e timeout de 5 s, aviso de 1.000 ms, limite absoluto de 30.000 ms, incerteza aceitável de 1.000 ms e limiar de salto local de 1.000 ms. O limite inclui a incerteza. Após três intervalos sem amostra válida, a ingestão fica bloqueada. |
| `last_event_at`, `last_received_at` | Evento da exchange e recepção local da última entrega WebSocket normalizada, ainda que recusada pela política temporal. A idade da recepção usa tempo monotônico. |
| `last_processed_at` | Instante local observado no início da normalização para escrita, consistente com o campo legado `available_at` de OHLCV v2. Pode preceder uma falha de gravação. |
| `last_persisted_at`, `last_effectively_available_at` | Observação local após retorno bem-sucedido do commit que inseriu ou atualizou uma linha. A visibilidade efetiva começa no commit SQLite e a primeira observação pós-commit é um limite superior. Ambos ficam ausentes quando o processo ainda não tem evidência pós-commit ou detecta salto durante aquela gravação. |
| `latest_final_open`, `checkpoint` | Abertura do último candle final persistido e próxima abertura a verificar. Comprimentos de intervalo podem ser usados para calcular o fim exclusivo. |
| `pending_gap_ranges`, `conflict_records` | Contagem de faixas ainda registradas e de divergências deduplicadas por série. Os contadores de dados ausentes ficam `null` se a consulta ao banco falhar. |
| `health` | `initializing`, `healthy`, `degraded`, `recovering`, `unavailable` ou `stopped`. Uma conexão ativa pode carregar séries silenciosas. Com o padrão de 10 s sem entrega a série fica indisponível. Conflitos ou gaps pendentes impedem o estado saudável. |
| Métricas do processo | Contadores cumulativos de eventos, escritas que alteraram linhas, rejeições, reconexões, erros, lacunas e conflitos. Taxas e CPU por núcleo usam a janela monotônica entre snapshots. Latências são a última amostra monotônica de recepção até processamento e de tentativa bem-sucedida de persistência. RSS em bytes depende de suporte da plataforma. A fila da aplicação expõe capacidade, profundidade e pico. O tamanho SQLite inclui o arquivo principal e WAL quando presente. |

O offset só orienta o teste de plausibilidade de eventos brutos quando a
incerteza é aceitável. No início, antes da primeira amostra, o coletor aceita
eventos até 2 s à frente da recepção. Após salto, extrapolação acima do limite
ou perda prolongada da amostra, o coletor descarta entregas inconsistentes
sem gravá-las e aguarda nova medição. Entregas enfileiradas antes de um salto
perdem validade. A recuperação verifica finais usando o menor relógio
observado menos a carência REST e conserva lacunas até confirmação. O relógio
da exchange na sondagem orienta a próxima tentativa de reparar lacunas. Séries com
divergências históricas ficam degradadas até haver uma política de resolução.
Os horários pós-commit e a última recepção são observações do processo ativo.
Depois de reiniciar, finais, checkpoint, lacunas e conflitos vêm do SQLite.
[ADR 0004](adr/0004-market-data-reliability.md)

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

## Derivativos Binance USD‑M v1

`FuturesObservation` contém o instrumento, o dado discriminado por `kind`,
o transporte e o recurso de origem. `PerpetualInstrument` identifica símbolo
nativo, ativos base, quote e margem, venue `binance`, mercado
`usd-m-futures` e tipo `PERPETUAL` ou `TRADIFI_PERPETUAL`. O catálogo
registra status e data de entrada conforme publicados. Todos os valores
financeiros usam Decimal serializado como texto.

| Contrato | Unidade e interpretação | Fonte |
| --- | --- | --- |
| OHLCV | Janela semiaberta, preço negociado em quote/base, volume em ativo base e volume em quote publicado pela fonte. A flag final distingue atualizações parciais. | REST `klines` e WS `kline` |
| Open interest | Quantidade em ativo base e, na série histórica, nocional em quote quando disponível. A leitura corrente publica a quantidade. | REST `openInterest` e `openInterestHist` |
| Funding aplicado | Taxa adimensional por aplicação, com sinal, horário efetivo, tipo e mark price associado quando publicados. | REST `fundingRate` |
| Funding anunciado | Taxa adimensional por aplicação e horário previsto para a próxima aplicação. | WS `markPrice`, campos `r` e `T` |
| Mark price e index price | Preços em quote/base em dois contratos distintos. | REST `premiumIndex` e WS `markPrice` |
| Long/short | Razão e frações adimensionais, segregadas em contas globais, contas dos top traders e posições dos top traders. Cada observação tem período. | REST `globalLongShortAccountRatio`, `topLongShortAccountRatio` e `topLongShortPositionRatio` |
| Liquidação observada | Lado da ordem forçada, estado, quantidade original e executada em ativo base, preços em quote/base. | WS `forceOrder` por símbolo |

Os volumes e as quantidades usam as unidades publicadas no USD‑M. Nenhum
campo estima contagem de contratos, nocional ausente ou fluxo Spot. As frações
de posicionamento são preservadas conforme a fonte mesmo quando o arredondamento
faz a soma divergir de 1. O feed de liquidações publica no máximo um snapshot
por símbolo por janela de 1 s e pode ficar silencioso. Ele permite identificar
ordens observadas com os campos publicados. O changelog oficial informa que
o snapshot prioriza a maior ordem de liquidação da janela.
[Catálogo REST](https://developers.binance.com/en/docs/catalog/core-trading-derivatives-trading-usd-s-m-futures/api/rest-api/market-data)
· [Streams e cobertura](https://developers.binance.info/en/docs/catalog/core-trading-derivatives-trading-usd-s-m-futures/api/ws-streams/market)
· [Changelog USD‑M](https://developers.binance.com/en/docs/products/derivatives-trading-usds-futures/change-log)

### Tempo e disponibilidade

- `event_at` representa a abertura do candle parcial, o limite exclusivo do
  candle final, a aplicação do funding REST, o fim da janela estatística, a
  hora da amostra de preço/open interest ou o horário de execução da ordem
  forçada. Para mark, index e funding anunciado no WS, o evento usa o horário
  da mensagem da fonte. O catálogo é uma observação sem horário de evento.
- `published_at` guarda `E` do WebSocket, o horário da mensagem na Binance.
  No REST o campo fica nulo. `collected_at` guarda a recepção local e
  `processed_at` a leitura local após a normalização.
- `available_at` marca o aceite local antes da persistência. Clock degradado,
  amostra vencida, salto de relógio,
  ordem temporal inconsistente ou candle parcial deixam a disponibilidade
  nula. Qualificar histórico REST usa a recepção atual como limite causal.
  Os timestamps de origem e de coleta são preservados.
- `SQLiteFuturesStore.research_as_of` usa o timestamp gravado em `committed_at`
  para selecionar variantes, deduplicar fontes e resolver conflitos em pesquisa.
  O certificado pode tornar-se visível após o timestamp que registra.
  `confirmable_as_of` retorna `FuturesUTCVisibilityError` enquanto faltar prova
  de visibilidade histórica em UTC. A CLI exige `read --research-only` para
  consultar o replay.

A deduplicação combina série, símbolo, chave de evento, procedência,
qualificação e valores exatos. Para candles finais a chave temporal é
a abertura da janela. Para liquidações, usa-se a hora de execução e a
assinatura dos campos da ordem publicados, pois o feed omite identificador
global. Eventos indistinguíveis pelo payload podem compartilhar uma identidade.
A migração aditiva `futures_schema=1` cria `futures_series_v1` e
`futures_liquidations_v1` dentro do SQLite v3.
[ADR 0005](adr/0005-binance-usdm-futures.md)


## Microestrutura Binance v1

Uma observação identifica exchange, mercado, símbolo, ativo base e ativo de
cotação. Preço representa cotação por unidade do ativo base e quantidade
representa unidades do ativo base nos mercados cobertos. Volume em cotação e
quantidade sem operações RPI aparecem quando publicados. Campos financeiros
são Decimal exato e saem como texto JSON. IDs inteiros são específicos da série.

| Registro | Identidade e semântica |
| --- | --- |
| Trade individual | `trade_id`, preço, quantidade, execução e `buyer_is_maker`. Comprador maker implica agressor vendedor. Comprador taker implica agressor comprador. |
| Trade agregado | `aggregate_trade_id`, primeiro e último trade ID, preço, quantidade e execução. Spot agrega preenchimentos do mesmo agressor, preço e instante. USD‑M agrega negócios com o mesmo preço e lado tomador em 100 ms. |
| Snapshot | Geração, `lastUpdateId`, limite e níveis com preço e quantidade positiva. |
| Delta | Geração e intervalo `U..u`. USD‑M inclui `pu`. Quantidade absoluta zero remove o nível. |
| Estado do book | Geração, estado, último ID e melhores níveis quando sincronizado. O spread observado é ask menos bid. Estados inválidos, em inicialização e desconectados carregam o motivo. |

Os trades Spot individuais usam `trade` no WebSocket, `trades` para amostras
REST recentes e `historicalTrades` para recuperação pública por ID onde o
endpoint responde. Os dois mercados usam `aggTrade` e `aggTrades` para
agregados. USD‑M usa o endpoint público de negócios recentes para trades
individuais e a rota `/market` para WebSocket agregado. O histórico individual
USD‑M exige chave. O histórico agregado USD‑M tem alcance de 48 horas.
Eventos ADL e do fundo de seguro ficam fora da cobertura dos negócios USD‑M.
A quantidade total agregada USD‑M inclui RPI. `non_rpi_quantity` carrega a
quantidade sem RPI quando fornecida. Os intervalos primeiro/último servem como
metadados do agregado e jamais geram linhas individuais por inferência.
[Mercado Spot REST](https://developers.binance.com/docs/binance-spot-api-docs/rest-api/market-data-endpoints) ·
[Mercado USD‑M REST](https://developers.binance.com/en/docs/catalog/core-trading-derivatives-trading-usd-s-m-futures/api/rest-api/market-data)

O book começa com o WebSocket e o snapshot REST. Spot descarta eventos até o
ID do snapshot e exige cobertura do próximo ID. USD‑M retém o evento que
contém o ID do snapshot e verifica `pu` contra o último `u` aplicado.
IDs antigos são descartados. Lacunas, payloads inválidos, cruzamentos ou fim
da faixa coberta invalidam a geração. O novo livro depende de outro snapshot.
O melhor preço é limitado à faixa observada no snapshot inicial. O book
regular USD‑M exclui níveis RPI. Snapshots e deltas aplicados podem ser
reproduzidos em ordem do cursor dentro da mesma geração. A leitura histórica
de estados sincronizados descreve aquele instante. `book-status` verifica o
estado atual e a idade do dado.
[Protocolo Spot](https://github.com/binance/binance-spot-api-docs/blob/master/web-socket-streams.md#how-to-manage-a-local-order-book-correctly) ·
[Protocolo USD‑M](https://developers.binance.com/en/docs/products/derivatives-trading-usds-futures/websocket-market-streams/How-to-manage-a-local-order-book-correctly)

### Qualificação e disponibilidade

Procedência preserva recurso, transporte, cobertura, execução ou horário do
evento, publicação, recebimento, processamento e elegibilidade pré-commit.
Timestamps indisponíveis permanecem nulos. `committed_at` é medido após
o commit do dado, com relógio saudável e a geração de relógio esperada.
Um book confirmável exige uma cadeia íntegra e qualificada desde o snapshot.
O cursor da microestrutura ordena inserções. Cortes de disponibilidade usam
`committed_at`, e conflitos registrados de uma identidade ficam em quarentena.
Dados provisórios, inconsistentes e não qualificados ficam acessíveis para
auditoria. Uma observação originalmente não qualificada permanece preservada
mesmo quando a mesma identidade ganha uma entrega qualificada.

Spot e USD‑M mantêm a disponibilidade pré-commit do respectivo contrato.
A Fase 1.5 acrescenta evidência efetiva separada. Bases antigas sem evidência
de commit ficam excluídas das consultas confirmatórias. A consulta de candles
Spot usa a revisão corrente e exclui conflitos descobertos depois do corte.
O modo auditoria também lê revisões finais Spot substituídas. O consumo
confirmatório de candles Spot segue bloqueado.
[Auditoria 1.6](reviews/phase1.6-market-data.md)

Nos trades, a F2.3 acrescenta recibo pós-commit da divergência. Conflitos
novos com recibo afetam cortes iguais ou posteriores à disponibilidade
efetiva. Conflitos legados sem timestamp ficam em quarentena em todos os
cortes. Pendências novas sem recibo ficam no ledger e não alteram a visão
do corte. Para métricas confirmatórias, verifique o ledger, a qualificação
e a cobertura de cada feed. [Auditoria de entrada 2.3](reviews/phase2.3-market-data-entry.md)

Observações de uma identidade podem carregar campos opcionais novos,
como classificação RPI. Cada enriquecimento tem seu próprio recibo e
cursor. Consumidores deduplicam e conciliam apenas versões visíveis no
corte. Reentrega saudável de uma divergência inicialmente sem relógio
acrescenta evidência sem alterar o original. `trade_conflict_status`
distingue IDs em quarentena no corte, legado sem timestamp e pendências
na leitura atual. Para uma verificação consistente, consulte essa
informação e a série de trades na mesma cópia congelada.
[Revisão do recorte](reviews/phase2.3-trade-flow.md)

### Estatísticas OHLCV

O envelope OHLCV Spot v3 e o candle Futures v2 incluem `statistics`
versionado. Ele contém `quote_volume`, `trade_count`,
`taker_buy_base_volume` e `taker_buy_quote_volume`. Spot v1/v2 e Futures v1
continuam legíveis. Estatísticas indisponíveis permanecem ausentes ou nulas.
O `quote_volume` do candle Futures v1 já existia e continua preservado.
[ADR 0006](adr/0006-binance-microstructure.md)

## Contratos quantitativos F2.1

`SeriesId` inclui venue, mercado, instrumento, origem, dataset, versão e
unidade. `Sample` carrega o fim do intervalo, instante de disponibilidade
efetiva e referência auditável. Uma amostra válida carrega Decimal exato.
Ausências explícitas têm qualidade própria e valor nulo. O chamador fornece
amostras qualificadas no corte, com revisões materiais resolvidas conforme
as regras da fonte.

`MetricParameters` registra tamanho, amostra mínima, passo e percentil
opcional. `MetricResult` registra identidade e versão da fórmula, séries,
janela, corte, disponibilidade, parâmetros, unidade, qualidade, cobertura
em linhas válidas e referências visíveis no corte. Guardar `as_of` junto do
resultado. O campo `available_at` de um resultado válido registra a
disponibilidade máxima de seus insumos, distinta do horário de computação.
[Fórmulas e limites](QUANTITATIVE_MODELS.md#métricas-fundamentais-v1)

## Candles de entrada e saídas de indicadores

`IndicatorBar` representa um candle final qualificado pelo chamador. A
abertura precede o fechamento, que ocorre até a disponibilidade efetiva.
Preços e volumes são Decimal exato. Os volumes distinguem base e cotação.
O chamador garante uma única identidade de série, cadência contínua,
sequência e resolução de conflitos para o corte. Preços e volumes seguem
a faixa numérica da F2.1.

`IndicatorResult` registra indicador, versão, parâmetros, série, janela,
corte, qualidade e referências. Resultados válidos têm componentes, unidades
e disponibilidade calculada a partir do maior carimbo do segmento. Estados
de aquecimento, lacuna, insuficiência, erro de domínio ou indisponibilidade
têm componentes ausentes. O zero calculado de um histograma válido permanece
um valor. A unidade de volume base e o calendário de anualização são
parâmetros explícitos de construção quando aplicáveis.
[Indicadores e convenções](QUANTITATIVE_MODELS.md#indicadores-técnicos-v1-disponíveis)
