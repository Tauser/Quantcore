# Histórico de entregas do projeto

Atualizado em 2026-11-30 (America/Sao_Paulo).

Pós-Fase 0: auditoria externa aprovada com ressalvas, conforme informado pelo usuário.
Harness otimizado pelo coordenador, sem subagentes: Sol/medium, dois filhos simultâneos
no máximo e profundidade um. Os 19 perfis foram preservados. Estado compacto e
validação da entrega mais recente: [SESSION_HANDOFF.md](../SESSION_HANDOFF.md).

Fase 0 implementada e validada localmente com as limitações operacionais abaixo.
Fases 1.1 a 1.3 implementadas e verificadas com Binance Spot público. A Fase 1.3
foi integrada à `main` após auditoria e teste externo de uma hora. A Fase 1.4
implementa coleta pública de perpétuos Binance USD‑M em branch própria.

## Entregas

- Python 3.14.4 em ambiente virtual local, dependências exatas registradas no lock.
- Pacote src/quantcore, contratos OHLCV imutáveis, UTC e Decimal exato.
- Configuração via ambiente, logs JSON, API liveness/OpenAPI sem GUI.
- Requisitos, arquitetura, ADR, backlog e documentação por motor.
- 19 perfis de agentes, oito skills locais e colaboração nativa real.
- Scripts de instalação, qualidade e smoke HTTP em loopback.

## Validação concluída

Gate integrado: 80 testes aprovados; Ruff lint/formatação, mypy e pip check sem erros.
Smoke HTTP real: health 200 e OpenAPI 200, servidor encerrado ao terminar.
Revisão independente Astra: 80 testes aprovados em execução separada, sem bloqueadores
restantes após correções. As oito skills passaram no validador skill-creator.
Veja [evidências](VALIDATION.md) e [revisão](reviews/phase0.md).

## Limites e próximas tarefas

Indicadores, sinais, backtesting, paper trading, notícias e ML seguem planejados.
Linux e ARM64 ainda não foram validados. A API local opera em loopback sem autenticação.

A configuração geral foi confirmada pelo app-server. O autocarregamento individual
dos TOML na sessão atual não é observável pela ferramenta de colaboração; os agentes
foram executados explicitamente com modelos e instruções solicitados. Uma nova sessão
deve confirmar reconhecimento dos perfis. Não houve substituição silenciosa de modelo.

A progressão sequencial autorizada e os bloqueios correntes constam no
[estado operacional](execution/STATE.md).

## Fase 2.1 — Fundação quantitativa

Contratos imutáveis, 19 métricas versionadas e janelas fixas com atualização
incremental, controle de continuidade e visibilidade no corte. O gate
passou com 320 testes e o smoke conferiu 110 médias sobre candles finais
USD‑M de BTC e ETH. [Auditoria e benchmark](reviews/phase2.1-quantitative-foundation.md)

## Expansão do planejamento de inteligência de mercado

- Os dez motores planejados estão rastreados pelos requisitos MI-01 a MI-10,
  pelos critérios de aceite do backlog e pela sequência do roadmap. A primeira
  fusão está planejada para F3, os primeiros estudos para F5 e a expansão de
  contexto macro, on-chain e notícias para F8.
- Atualizados MASTER_PLAN, ARCHITECTURE, REQUIREMENTS, DATA_CONTRACTS, ROADMAP,
  BACKLOG e AGENT_REGISTRY. Criados o [registro de fontes](DATA_SOURCE_REGISTRY.md),
  as [hipóteses de pesquisa](RESEARCH_HYPOTHESES.md), a [especificação de fusão](MARKET_FUSION.md)
  e o [ADR 0002](adr/0002-market-intelligence.md).
- Validação desta entrega com `.\.venv\Scripts\python.exe scripts/check.py` no
  Python 3.14.4. Passaram os 80 testes, Ruff lint e formatação, mypy, pip check e
  o validador de 19 perfis e oito referências de skills.
- A triagem de fontes foi documental. Custos, licenças, latência e cobertura
  histórica ainda precisam de verificação por dataset e endpoint. Motores e
  contratos futuros permanecem no planejamento.

## Fase 1.1 — Market Data Foundation

- Entrega em `src/quantcore/market_data` com CLI, adaptador REST assíncrono,
  ingestão paginada e SQLite v1. A configuração e os logs JSON reutilizam a
  infraestrutura da Fase 0. O HTTPX já fixado no lock passou a dependência
  de execução. O contrato OHLCV v1 e os perfis do harness foram preservados.
- A coleta resolve `BASE/QUOTE` via `exchangeInfo`, consulta o relógio da
  Binance em `/api/v3/time` e obtém candles em `/api/v3/klines`. Documentação
  oficial consultada em 2026-11-30. [Endpoints públicos](https://developers.binance.com/en/docs/products/spot/faqs/market_data_only) · [Campos de kline](https://developers.binance.com/en/docs/catalog/core-trading-spot-trading/api/rest-api/market#klinecandlestick-data) · [Limites REST](https://developers.binance.com/en/docs/products/spot/rest-api)
- Gate `.\.venv\Scripts\python.exe scripts/check.py` no Python 3.14.4.
  **120 testes passaram**, com Ruff lint/formatação, mypy, pip check e
  validação dos 19 perfis e oito referências de skills. A suíte usa fixtures
  identificadas e roda sem rede. O smoke da Fase 0 confirmou health e OpenAPI HTTP 200.
- Smoke online `.\.venv\Scripts\python.exe scripts/smoke_binance.py` em
  2026-11-30. Consultou **1.381 símbolos negociáveis** e coletou **5 candles finais**
  de BTC/USDT 1m no recorte de 2024-01-01, das 00:00 às 00:05 UTC, em três páginas.
  Gravou e reabriu o SQLite temporário. A segunda coleta manteve cinco registros
  idênticos, com zero novas linhas, zero atualizações e zero lacunas. A execução
  direta do comando `backfill` também gravou os cinco candles no mesmo recorte.
- Limites verificados. A resposta REST traz horário de fechamento, com
  `is_final` inferido pelo corte temporal, e pode ter atraso de publicação.
  No smoke, a Binance retornou horário cerca de dez segundos à frente do local.
  A coleta usa o menor relógio como corte e expõe ambos no relatório. Os candles
  de calendário mensal, as cotas distribuídas por IP e o armazenamento de
  versões históricas ficam fora deste incremento. O banco do smoke é temporário.
  [Contratos](DATA_CONTRACTS.md) · [Uso local](../README.md#coletar-binance-spot)

## Fase 1.2 — Real-Time Market Data

- Coletor WebSocket assíncrono e configurável em
  `src/quantcore/market_data/{websocket,streaming}.py`, exposto pelo comando
  `python -m quantcore.market_data stream`. A assinatura precede a recuperação
  REST. Filas limitadas, reconexão com jitter, supervisão e logs JSON operam
  no processo. [Uso local](../README.md#coleta-contínua)
- O SQLite v2 migra a base da Fase 1.1, mantém leituras OHLCV v1 e grava
  OHLCV v2 com relógios independentes. Consultas têm recorte e limite.
  A recuperação trabalha por páginas, mantém lacunas pendentes entre
  reinícios e registra divergências REST/WebSocket. O limitador REST é
  compartilhado pelos clientes do processo. [Contratos](DATA_CONTRACTS.md)
  · [ADR 0003](adr/0003-binance-spot-streaming.md)
- Gate em Windows com Python 3.14.4. O comando
  `.\.venv\Scripts\python.exe scripts/check.py` encerrou com código 0.
  Passaram **149 testes**, incluindo 29 casos novos sem rede, Ruff lint e
  formatação, mypy, pip check e a validação de 19 perfis e oito referências
  de skills. O comando `stream --help` exibiu os parâmetros de operação.
- Smoke público `.\.venv\Scripts\python.exe scripts/smoke_binance_stream.py`
  em 2026-11-30, código 0. Na execução às 07:46 UTC, BTC/USDT 1m persistiu
  **dois finais REST e um final explícito WebSocket** em três chaves únicas,
  reabertas no SQLite temporário. Houve zero falhas de persistência,
  duplicações, lacunas e eventos inválidos nessa execução. Para o candle de
  abertura 07:46 UTC, a exchange marcou o evento às 07:47:00.029 UTC, o
  recebimento local ocorreu às 07:46:49.607039 UTC e a disponibilidade às
  07:46:49.607268 UTC. A amostra REST de relógio informou **+10.427,1 ms**.
- Smoke público legado `.\.venv\Scripts\python.exe scripts/smoke_binance.py`
  às 07:49 UTC, código 0. O catálogo retornou 1.381 símbolos. Cinco candles
  finais de BTC/USDT 1m foram persistidos em três páginas. O replay conservou
  as cinco linhas, sem lacunas no recorte.
- A reconexão, o timeout, o aviso de encerramento, a saturação e os gaps
  foram exercitados na suíte determinística. O smoke constatou a coleta com
  a conexão ativa. REST reconstrói finais com carência padrão de 30 segundos,
  sujeita à publicação da Binance. Limites locais cobrem o processo.
  O banco mantém a observação corrente e divergências auditadas.

## Fase 1.3 — Market Data Reliability

- Sondagem independente de `/api/v3/time`, RTT monotônico por tentativa,
  estimativa com incerteza, limites configuráveis e bloqueio temporal.
  O snapshot por série distingue evento, recepção, processamento e
  observação pós-commit. Silêncio, conflitos e gaps afetam a saúde da série.
  [Contrato operacional](DATA_CONTRACTS.md#status-operacional-da-coleta-spot)
- Cinco amostras às 08:05 UTC mostraram a Binance aproximadamente 10,425 s à
  frente da recepção local. `w32tm /query /status` retornou fonte
  `Local CMOS Clock`, estado não sincronizado e última sincronização
  bem-sucedida não especificada. Isso é compatível com um relógio local atrasado.
  Na execução final, o RTT de 278,11 ms produziu offset estimado de +10.563,06 ms
  com incerteza de ±140,06 ms. O relógio ficou degradado pelo limiar de aviso.
- SQLite v3 preserva OHLCV v1/v2 e acrescenta índices para último final e
  conflitos por série. `EXPLAIN QUERY PLAN` antes da mudança usou a chave
  primária; a consulta final usa `candles_latest_final`. Em rollback
  DELETE, um leitor com transação aberta reteve o commit de um escritor.
  A suíte confirmou que o escritor conclui após a liberação do leitor.
  O subprocesso interrompido preservou commits anteriores, descartou a
  transação incompleta e reabriu com o gap e o checkpoint originais.
  [ADR 0004](adr/0004-market-data-reliability.md)
- `.\.venv\Scripts\python.exe scripts/check.py` passou no Python 3.14.4 com
  **158 testes**, Ruff lint e formatação, mypy, pip check, 19 perfis e oito
  referências de skills. Inclui salto com evento enfileirado, séries
  silenciosas, falha temporária de escrita, retomada com gap, desconexões
  sucessivas e migrações de banco.
- `.\.venv\Scripts\python.exe scripts/smoke_binance_stream.py` passou às
  08:14 UTC com BTC/USDT e ETH/USDT em 1s e 1m. Cada série 1s reteve
  42 finais REST e 50 WebSocket. Cada série 1m reteve três finais REST
  e um WebSocket. O banco reabriu com 192 chaves finais, `integrity_check`
  em `ok`, sem falhas de persistência, gaps registrados ou conflitos.
  `scripts/smoke_binance.py` também passou e preservou cinco finais REST
  após replay, com zero lacunas.
- A CLI pública com BTC/USDT, 1s e `--duration 7` encerrou normalmente.
  Emitiu três snapshots, registrou sete escritas e terminou com fila vazia.

### Carga sintética medida

`.\.venv\Scripts\python.exe tests/benchmark_market_data.py` passou com 40
rodadas em cada cenário, em Windows 11, AMD Family 25 Model 97 com 24 CPUs
lógicas, Python 3.14.4 e SQLite 3.50.4 em DELETE/EXTRA. O tempo inclui o
coletor e a persistência em arquivo temporário. A latência vai da entrega
do frame simulado ao retorno do commit. Em todos os cenários a fila chegou
ao limite de 64 e drenou para zero, com commits para todos os eventos.

| Séries | Eventos | Eventos/s | p50 (ms) | p95 (ms) | p99 (ms) | RSS máx. amostrado (MiB) | CPU (% de um núcleo) | SQLite (bytes) |
| ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: |
| 10 | 400 | 2.647,0 | 42,58 | 48,81 | 50,60 | 58,72 | 72,4 | 389.120 |
| 25 | 1.000 | 1.969,5 | 65,22 | 99,85 | 101,41 | 59,20 | 64,6 | 901.120 |
| 50 | 2.000 | 2.693,3 | 29,06 | 127,37 | 129,62 | 59,87 | 75,7 | 1.761.280 |
| 100 | 4.000 | 1.907,6 | 61,19 | 109,15 | 120,69 | 60,88 | 73,0 | 3.489.792 |

O banco de 4.000 linhas usou cerca de 872 bytes por final com índices, o que
projeta aproximadamente 1,20 MiB/dia por série de 1m ou 71,89 MiB/dia por
série de 1s sob o mesmo perfil. Tamanho dos payloads, reutilização de páginas,
conflitos retidos e arquivos de journal variam em produção. A amostra mede
rajadas locais curtas. Operação prolongada, capacidade em rede e desempenho
com WAL corrigido permanecem por medir. [Comandos e critérios](../README.md#verificar-estabilidade-e-recuperação)

### Auditoria e operação real de uma hora

Evidências externas fornecidas para o commit auditado `a07f9d9`. A integração
à `main` foi registrada no merge `3ec326a` pelo [PR #1](https://github.com/Tauser/Quantcore/pull/1).

| Medição | Resultado externo |
| --- | ---: |
| Snapshots operacionais | 671 |
| Candles finais | 7.406 |
| Eventos WebSocket recebidos | 10.451 |
| Lacunas internas, conflitos e falhas de persistência | 0 cada |
| Reconexões e erros REST/WebSocket | 0 cada |
| Integridade SQLite | OK |
| Fila máxima | 11/256 |
| RAM máxima amostrada | 76,84 MiB |
| Offset temporal final | −10,62 ms |
| Saltos de relógio detectados | 1 |
| Eventos rejeitados pela proteção temporal | 18 |
| Finais com disponibilidade local anterior ao fechamento | 68 |

As 68 anomalias de disponibilidade são atribuídas ao offset inicial no
relato externo. A qualificação dos registros anteriores à sincronização,
a validação WAL em runtime corrigido e o teste prolongado de memória seguem
pendentes. Os timestamps originais foram preservados.

## Fase 1.4 — Derivatives Market Data

Contratos v1 para catálogo de perpétuos, candles, funding aplicado e anunciado,
open interest em quantidade e nocional, preços mark e index, três populações
long/short e liquidações observadas. REST e WebSocket usam os endpoints
USD‑M e compartilham infraestrutura HTTP, relógio e SQLite com Spot.
[ADR 0005](adr/0005-binance-usdm-futures.md)

A CLI oferece catálogo, coleta histórica paginada e coleta contínua. O
namespace SQLite de derivativos usa migração aditiva e mantém `user_version=3`.
[Acesso e operação](../README.md#coletar-perpétuos-binance-usdm)

### Validação offline

`.\.venv\Scripts\python.exe scripts/check.py` retornou código 0 no Python 3.14.4.
Ruff, mypy, pip check e **176 testes** passaram. Os testes sintéticos desta
fase cobrem unidades, precisão, paginação com ausência de dados,
retenção, cooldown HTTP, reconexão, atraso e dedupe, filtragem temporal,
rollback e compatibilidade com o SQLite Spot.

### Smokes públicos de 2026-11-30

Execuções da CLI da [documentação](../README.md#coletar-perpétuos-binance-usdm),
em Windows com SQLite temporário e código de saída 0.

- **REST** `history`, janela de 12 h, candles 1m, estatísticas 5m e
  `--snapshots`. Cada símbolo retornou 719 candles finais, uma taxa
  aplicada, 144 observações de open interest histórico, 144 observações por
  população long/short e três snapshots. Foram 2.598 observações de mercado
  qualificadas e dois registros de catálogo. Nenhuma página vazia. SQLite
  `integrity_check` retornou `ok`.
- **WebSocket** `stream --seconds 120`, com 840 frames e 1.312 observações
  gravadas. Cada símbolo produziu 118 amostras de mark, 118 de index, 118
  de funding anunciado, dois candles finais e uma liquidação observada.
  A fila atingiu 2 de 256. Houve zero reconexões, frames inválidos, eventos
  atrasados, duplicatas, falhas de relógio e falhas de persistência.
  SQLite `integrity_check` retornou `ok`.

O smoke cobre dois perpétuos cripto e uma janela curta. As estatísticas de
posicionamento têm janela móvel. A documentação atual descreve as duas rotas
de top traders como `MARKET_DATA` com cabeçalho de API key, embora ambas
tenham respondido sem credenciais nesta execução. Restrições futuras ou
regionais podem alterar essa disponibilidade.
[Binance USD‑M REST](https://developers.binance.com/en/docs/catalog/core-trading-derivatives-trading-usd-s-m-futures/api/rest-api/market-data)

O stream retoma após desconexão. Reconexão sob falha foi verificada com
fixtures sintéticas. Candles finais em janelas perdidas podem ser solicitados
pela CLI histórica. Eventos de liquidação são amostras da publicação e a
ausência de evento recebido não confirma ausência de liquidações.
[Contrato de derivativos](DATA_CONTRACTS.md#derivativos-binance-usdm-v1)


## Fase 1.5 — Microestrutura e fundação de dados

A `main` recebeu por fast-forward a Fase 1.4 auditada em
`aa36d77750fef84ae7b682834157fc491a7fc1cf`. A Fase 1.5 está em
`codex/market-microstructure`.
[ADR 0006](adr/0006-binance-microstructure.md) ·
[Contratos](DATA_CONTRACTS.md#microestrutura-binance-v1) ·
[CLI](../README.md#coletar-e-consultar-microestrutura-binance)

### Gate offline

`scripts/check.py` no venv retornou código 0 em Windows com Python 3.14.4.
Aprovados 196 testes, Ruff, Ruff format, mypy, pip check, 19 perfis e oito
referências de skills. Os testes sintéticos cobrem gaps e reinício de book,
backpressure, deduplicação e reparo dos intervalos de trades, conflitos,
corte pós-commit, revisões legadas, retries de SQLite, polling repetido e
recuperação de candles USD‑M com checkpoint e lacunas persistidas.

### Benchmark sintético

`tests/benchmark_microstructure.py --events 12000 --batch 256 --queue 1024 --repeats 3`.
Três bancos novos, parsing de frames sintéticos de trades individuais Spot,
fila limitada, commit dos dados e registro pós-commit. Windows, AMD64 Family
25 Model 97 com 24 CPUs lógicas, Python 3.14.4 e SQLite 3.50.4 em DELETE/EXTRA.

| Execução | Eventos/s | Escrita p50/p95/p99 (ms por lote) | Fila p95 (ms) | RSS máx. amostrado (MiB) | CPU de um núcleo |
| --- | ---: | ---: | ---: | ---: | ---: |
| 1 | 755,51 | 308,16 / 475,88 / 671,69 | 1.806,91 | 51,42 | 5,71% |
| 2 | 793,83 | 281,89 / 457,29 / 743,92 | 1.811,73 | 54,41 | 6,31% |
| 3 | 788,44 | 287,72 / 466,15 / 728,88 | 1.822,43 | 54,70 | 5,65% |

Os três bancos tinham 12.083.200 bytes, 12.000 linhas persistidas e
`integrity_check = ok`. Cada rodada chegou a 1024 entradas de fila e
suspendeu o produtor 43 vezes. O tamanho observado nesse cenário equivale a
cerca de 1.007 bytes por trade, ou 8,7 GB/dia a 100 trades persistidos por
segundo de forma sustentada. Snapshots, deltas e variantes de qualidade têm
outros tamanhos. Não há expiração automática nem projeção de capacidade
para uso sustentado com base nesses resultados.

### Smokes públicos

Execuções em 2026-11-30 com BTCUSDT e ETHUSDT, sem autenticação. Os
comandos `microstructure collect` rodaram por 40 segundos em cada mercado,
com 1000 níveis por snapshot e fila de 4096 entregas por stream.

| Mercado | Trades individuais | Agregados | Snapshots REST | Deltas aplicados | Pico da fila | RSS máx. amostrado | Tamanho SQLite |
| --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: |
| Spot | 4.779 | 2.538 | 2 | 542 | 378 | 85,42 MiB | 9.756.672 bytes |
| USD‑M | 12.227 | 5.454 | 2 | 650 | 750 | 104,95 MiB | 26.124.288 bytes |

Os quatro books sincronizaram e gravaram a transição para desconectado no
fim. Os smokes finais tiveram zero falhas de escrita, reconexões e
saturações. Picos amostrados de persistência de 450,29 e 604,75 linhas/s e
CPU de 5,78% e 13,59% de um núcleo, respectivamente. O smoke inicial
observou contenção em DELETE/EXTRA e saturação Spot. A versão final serializa
as escritas por coletor, agrupa entregas e drena trades aceitos ao encerrar.
Os resultados refletem as janelas observadas.

O Spot fechou a amostra com dois intervalos pendentes de IDs, envolvendo
três IDs individuais e dois agregados. USD‑M fechou com quatro intervalos
individuais e um agregado. O polling público individual USD‑M amostra a
janela recente. O intervalo numérico de uma lacuna indica cobertura a
investigar. Ele não comprova que cada ID corresponde a um trade publicado.

`futures stream --seconds 75 --funding-seconds 60 --metrics-seconds 15`
recebeu 644 frames e 40 observações REST, com 970 inserções durante a coleta.
A repetição da janela de funding resultou em seis duplicações. Persistiu 6
taxas aplicadas, 6 amostras de open interest, 6 por população long/short,
4 finais via REST, dois checkpoints e 16 liquidações observadas. A fila
chegou a 20/256, com zero falhas de persistência, lacunas de candles ou
reconexões. As três bases dos smokes finais retornaram `integrity_check = ok`
e os comandos encerraram com código 0.

Os bancos e logs locais ficam em `.artifacts/phase15-{spot,usdm,futures}-release.*`.
A evidência de falhas e reparo forçados vem dos testes sintéticos.
A versão da Binance consultada e as regras dos protocolos estão no
[ADR 0006](adr/0006-binance-microstructure.md).

### Pendências operacionais

O arquivo local `market-soak.jsonl` contém os 671 snapshots operacionais
externos. O banco com os candles individuais da Fase 1.3 não estava no
workspace. As 68 anomalias seguem como contagem externa até a auditoria
com o banco original por `audit-spot-candles`. O teste sintético valida o
mesmo tipo de inconsistência e a preservação do registro ao substituir
sua revisão. Mantêm-se pendentes a validação WAL em runtime corrigido e
a medição prolongada de memória, capacidade das filas e crescimento.
