# F2.5 — checkpoint de implementação

Incremento em andamento na branch `codex/quantitative-feature-engine`, a
partir de `0c55d83`. Este documento registra o escopo executado; não é uma
aprovação integral da F2.5 nem do gate integrado da Fase 2.

Há contratos para registro versionado e grafo de dependências, snapshots de
estatísticas e normalizações com corte explícito, cache limitado, persistência
SQLite seletiva e CLI. A agregação OHLCV usa calendários UTC, diferencia
nativo e derivado e rejeita janelas abertas, lacunas e conflitos conhecidos.
O chamador é responsável por entregar todas as revisões relevantes conhecidas
no corte; a declaração de completude não é uma prova independente de origem.

Smoke real offline: `./.venv/Scripts/python.exe scripts/smoke_feature_engine.py`.
Snapshot USD-M BTCUSDT, 40 candles de 1m e oito agregados de 5m em
`[2026-12-03 04:00, 04:40)` UTC, corte 06:43:00.263319 UTC. Foram
conferidos 120 valores contra referência independente. Um microssegundo antes
do commit não havia amostras elegíveis. Arquivo fonte SHA-256
`22a5afbfae765399d40504265548eb045acbf63d08610e844de7f79947504c1c`.
O smoke não valida outras famílias de dados ou mercados.

Um adaptador adicional lê as variantes duráveis de candles USD-M e detecta
conflitos no OHLCV completo, mesmo quando o fechamento coincide. O comando
`./.venv/Scripts/python.exe scripts/smoke_feature_sources.py` repetiu a leitura
do snapshot congelado: zero amostras antes do commit e 40 amostras qualificadas
e 40 variantes no corte. A avaliação causal de indicadores foi testada com
fixtures. Um bundle tipado combina snapshots e indicadores por instrumento e
corte; sua validação não substitui a qualificação da fonte. O adaptador de
indicadores ainda requer revisão completa das barras pelo chamador.
No mesmo snapshot real, `./.venv/Scripts/python.exe scripts/smoke_feature_bundle.py`
conferiu a média e a SMA de cinco candles contra cálculo manual (58.916,88
USDT), compondo ambas no mesmo corte e instrumento. O teste não implica
aprovação dos demais métodos ou fontes.

`./.venv/Scripts/python.exe scripts/smoke_feature_derivatives.py` validou
leituras PIT de OI e funding em cópias dos bancos congelados. Em BTCUSDT e
ETHUSDT, o stream contém por ativo três OI de 5m, três funding aplicados e
59 anúncios; outra amostra contém 288 OI de 5m e um snapshot por ativo. As
dez populações não apresentaram variantes antes do primeiro commit; anúncios
mantêm o horário de aplicação futuro. Hashes e intervalos são emitidos pelo
script. A consulta não demonstra cobertura da fonte upstream.

## Achado causal em revisão

Uma auditoria reproduziu uma corrida no `SQLiteFuturesStore`: o relógio do
certificado é lido após o commit dos dados, mas antes da transação que publica
esse certificado. Uma consulta feita entre esses dois instantes pode retornar
zero variantes; uma consulta posterior com o mesmo corte pode retorná-las.
Portanto o timestamp preservado não prova, sozinho, que o certificado já era
visível a um leitor naquele corte. As contagens anteriores são replays do estado
persistido, não evidência de que um leitor as observou naquele instante.
Até haver testemunho durável de observação ou solução equivalente validada,
o consumo confirmatório PIT histórico por essa via permanece bloqueado.
O achado também afeta as alegações históricas das evidências USD-M de F2.4;
preservam-se os resultados calculados e seus limites, sem afirmar invariância
da leitura no corte sob publicação concorrente.
O envelope de derivativos e o bundle preservam metadados declarados e hashes,
mas não demonstram, por si, a publicação do certificado ou uma visão comum
de todas as fontes. Um recibo posterior não qualifica uma decisão anterior.
Uma solução em desenvolvimento registra uma leitura integral observada sob
barreira e relógio supervisionado; a preservação durável do recibo e sua
vinculação aos resultados ainda precisam ser validadas antes de liberar o PIT.
O protótipo conserva a visão local em SQLite separado, com teste de barreira,
reinício e corrupção. Seu hash não autentica o produtor nem identifica a
instância física. Os limites de incerteza do relógio e a vinculação do recibo
aos cálculos ainda precisam ser incorporados à avaliação confirmatória.

`scripts/smoke_witness_clock.py` consultou o horário público da Binance e
observou uma cópia do snapshot de OI BTCUSDT no instante local
2026-12-04 01:55:36.889059 UTC. O monitor reportou offset estimado de
146,265 ms e incerteza de 289,407 ms. O recibo
`8f247fa051c4e9241192ea84205efe0613fa62a330dbe235f10da1cbf6d9e288`
foi preservado em `.artifacts/audit-2.5/witnesses.sqlite`; 288 observações
foram recalculadas pelo novo contrato `WitnessedDerivative`. A incerteza não
está incorporada ao corte do resultado, portanto este smoke não libera uso
confirmatório de decisões em um UTC exato nem valida cortes anteriores.
O recibo e o snapshot local não demonstram cobertura upstream ou autenticidade.

## Intervalos condicionais de relógio

`WitnessClockBounds` associa ao hash de um testemunho um intervalo declarado
para o instante observado. Com offset `o`, incerteza `u` e limite de deriva
`d`, os extremos são `observado + o − u − d` e `observado + o + u + d`,
arredondados para fora ao microssegundo. Os cálculos usam frações exatas e
testes com contexto Decimal reduzido. `ClockBoundedDerivative` verifica o
vínculo e recalcula o resultado, mas permanece `research_only`: as premissas
de offset, incerteza e deriva são fornecidas pelo chamador e não autenticadas.

Revisão matemática independente, somente por inspeção: se uma barreira impede
escritas entre dois marcos A e B e seus instantes reais estão nos intervalos
`[L_A,U_A]` e `[L_B,U_B]`, a visão local só é comprovadamente estável em
um corte `t` quando `U_A ≤ t < L_B` (a extremidade de desbloqueio é excluída
por cautela). Para garantir que a leitura já havia
terminado nesse corte, o primeiro marco deve ser posterior à leitura. Se o
intervalo for vazio, nenhum corte é comprovado. Ainda não há implementação
integrada desses marcos, evidência de erro absoluto da referência, limite de
deriva nem recibo de conclusão do cálculo. O relógio atual também não registra
uma âncora monotônica comprovadamente pareada ao instante de recepção da sonda.
Não se pode promover esses limites declarados a disponibilidade UTC exata.
O cálculo da janela condicional usa extremidade superior exclusiva e retorna
ausência de janela quando os intervalos se sobrepõem ou apenas se tocam.
O gate `./.venv/Scripts/python.exe scripts/check.py` passou com 652 testes,
Ruff, mypy, pip check e validação estática do harness (Python 3.14.4). Os
novos testes são sintéticos; não há alegação de prova temporal real.

Gate posterior: `./.venv/Scripts/python.exe scripts/check.py` passou com
588 testes, Ruff, mypy, pip check e validação estática do harness. Revisões de
fonte identificaram grade UTC incorreta e conflito anterior a uma lacuna;
ambos receberam correções e testes. Unidades base dos indicadores exigem
metadados tipados de instrumento compatíveis. Este é um gate intermediário.
Uma execução posterior do mesmo gate passou com 628 testes, durante a
integração do bundle de derivativos; não constitui o gate final da F2.5.
O gate subsequente passou com 647 testes, Ruff, mypy, pip check e validação
estática do harness. O recibo foi testado com dados sintéticos; falta
qualificação de relógio real e integração completa ao cálculo.
O gate seguinte passou com 648 testes antes da adição do smoke de relógio;
o cálculo testemunhado foi validado em teste sintético e no smoke descrito.
Um novo gate passou com 649 testes após o teste de funding anunciado. O
resultado `WitnessedDerivative` é marcado `research_only`; seu campo de
feature isolado ainda não transmite essa restrição a um bundle genérico.

Gate intermediário `./.venv/Scripts/python.exe scripts/check.py`: 568 testes,
Ruff lint e formato, mypy, pip check e validação estática de 19 perfis e oito
skills. Uma revisão por agente que não implementou o núcleo identificou
lacunas na borda inicial da janela, processamento de commits simultâneos e
ordenação de variantes. As correções têm testes adversariais; a completude do
grupo segue sujeita à origem. Este gate não aprova o incremento completo.

Benchmark sintético `./.venv/Scripts/python.exe tests/benchmark_feature_engine.py`,
Windows 11, Ryzen 9 7900X, Python 3.14.4, uma série, 256 pontos, três
features, 30 execuções com 29 acertos de cache: 247,24 snapshots/s; p50
1,1493 ms, p95 1,333 ms, p99 87,152 ms incluindo primeira execução sem
cache; CPU 0,109375 s; pico Python sem cache 181.611 bytes e pico de working
set do processo 37.462.016 bytes. Amostra pequena, mistura cache/frio e não
representa operação contínua ou concorrente.

Persistem critérios a verificar: integração do executor com todas as famílias
e dependências versionadas, prova de origem e completude PIT junto às fontes,
smokes proporcionais às fontes elegíveis, benchmark multidimensional, relatório
integrado da Fase 2 e gate final. Candles Spot seguem sujeitos à restrição
documentada na F1.6; liquidações continuam amostrais. Não avançar para F3
com base neste checkpoint.

### Captura sob barreira e reprodução de bundle com recibo v2

O teste com uma segunda conexão SQLite tentou adquirir uma transação de escrita
nos dois marcos e só conseguiu após o encerramento da leitura. Um salto de
relógio no último marco desqualificou o recibo. O teste de replay persistiu
bundle e recibo em bancos separados e exerceu ausência de recibo, ausência de
referência e divergência do valor recalculado. A revisão deste recorte foi local.

O comando `.venv/Scripts/python.exe scripts/smoke_witness_clock.py` releu
288 observações de OI BTCUSDT 5m do snapshot USD-M congelado. No replay com
persistência, os marcos do relógio local foram 02:21:39.008030 e 02:21:39.019862,
em 2026-12-04 UTC. Intervalo local de 11,832 ms, offset estimado de +157,277 ms
e incerteza estimada de 297,551 ms. Sob essas estimativas a janela condicional
é vazia mesmo com deriva assumida zero. O resultado reproduzido permanece
`research_only`. A medição descreve exclusivamente a leitura da cópia local.

- Recibo em `.artifacts/audit-2.5/witnesses.sqlite`, SHA-256
  `a2c3101f181b326f4a8d6e42dff9402bb221f7fb68ea77fd412b509d3132e24f`.
- Bundle em `.artifacts/audit-2.5/witness-bundles.sqlite`, identidade
  `454869258020edb55d45c86176090ed38ee506a8b992fa1a017b2891651d17af`.

Gate completo com Python 3.14.4 via .venv/Scripts/python.exe scripts/check.py. Ruff, formato, mypy (73 arquivos), pytest (655 testes), pip check e validação dos 19 perfis e oito skills passaram.

### Execução pelo catálogo versionado

O executor de snapshots usa o DAG no lote e no replay incremental. Em teste
instrumentado, a seleção de cinco saídas criou duas janelas, média e z-score.
A repetição da mesma requisição reutilizou o snapshot. Uma revisão em janela
constante preservou o erro de domínio das normalizações com escala zero.
O lote de indicadores compartilha a seleção temporal das barras. SMA e EMA
foram comparadas com duas janelas nativas independentes. OI e funding aceitam
seleção por versão e validam a população do recibo antes do cálculo.

O smoke offline `scripts/smoke_feature_engine.py` confirmou 108 valores de
1m e 12 de 5m no arquivo BTCUSDT de SHA-256
`22a5afbfae765399d40504265548eb045acbf63d08610e844de7f79947504c1c`.
O comando `scripts/smoke_feature_bundle.py` reproduziu no mesmo recorte
a SMA de 58.916,88 USDT e a identidade
`d67b199db2a90c0a4e7431e4f0d0e49049b5d1dff96e572b52f6b9a849f967dc`.
A comparação valida o cálculo sobre a cópia congelada. O bloqueio temporal
do certificado USD-M continua aplicável.

O bundle persistido de OI também reproduziu as 288 observações do recibo
`a2c3101f181b326f4a8d6e42dff9402bb221f7fb68ea77fd412b509d3132e24f`
com elegibilidade `research_only`.

#### Custo dos snapshots

O benchmark serial `scripts/benchmark_feature_engine_real.py` usou o mesmo
snapshot de BTCUSDT em Windows 11 build 26300, Ryzen 9 7900X, 24 CPUs lógicas,
Python 3.14.4. O especialista de performance mediu 1.000 chamadas por
configuração e modo. Foram 16.000 chamadas com 8.000 acertos de cache,
7,90625 s de CPU, 8,06728 s de tempo decorrido somado nos blocos e pico de
51.658.752 bytes de memória residente do processo, incluindo preparação.
O teste variou cadência, janela, histórico, seleção de features e cache.

| Cadência / janela | Cache | p50 ms | p95 ms | p99 ms | Snapshots/s |
| --- | --- | ---: | ---: | ---: | ---: |
| 1m / 40 | Desligado | 3,9796 | 4,6865 | 5,1280 | 269,26 |
| 1m / 40 | Aquecido | 0,3445 | 0,3649 | 0,3822 | 2.987,64 |
| 5m / 8 | Desligado | 0,5603 | 0,6287 | 0,7057 | 1.818,22 |
| 5m / 8 | Aquecido | 0,0828 | 0,0973 | 0,1171 | 12.481,51 |

Estas quatro linhas descrevem a seleção de soma, média e percentil normalizado
no último endpoint de cada cadência. O tempo cobre o cálculo em memória para
um instrumento e corte fixo. Persistem a medição multiativo e o gate integrado.

#### Cobertura dos trades e validação da entrega

O comando `scripts/smoke_orderflow.py --snapshot` foi executado para
`.artifacts/audit-2.3/spot.sqlite` e `.artifacts/audit-2.3/usd-m-futures.sqlite`.
Na janela de 2026-11-30 das 19:36:00 às 19:36:20 UTC, com corte às 19:37:37,
o DAG processou 947 trades BTCUSDT e 352 ETHUSDT no Spot, e 1.146 BTCUSDT e
1.083 ETHUSDT no USD-M. As três features compartilharam revisão e cobertura.
Totais de compra, venda, nocional, VWAP, perfil e delta acumulado foram
conferidos com os registros do recorte. A classificação é cobertura parcial
observada. O smoke também releu 379 estados do book pelo caminho nativo da F2.3.

O gate de código `.venv/Scripts/python.exe scripts/check.py` passou no Python
3.14.4, com 672 testes, Ruff, formato, mypy em 74 arquivos, pip check e
validação estática dos 19 perfis e oito skills. O gerente revisou as alterações
e repetiu os smokes offline. A integração do book ao DAG, o benchmark
multiativo e a qualificação temporal e de origem seguem em aberto.

### Integração do book e alinhamento com negócios observados

O DAG calcula uma vez cada nó requerido pela seleção. A análise da visão mais
recente alimenta a comparação do book. Esta e o fluxo de trades alimentam a
comparação descritiva no mesmo corte. Os testes, escritos separadamente da
implementação, verificam paridade com funções nativas, reuso no mesmo corte,
revisão tardia, intervalo semiaberto, geração, predecessor, recibos, idade
máxima, versões e a diferença entre entrada ausente e população observada vazia.

O smoke `scripts/smoke_orderflow.py --snapshot` foi repetido nos arquivos
`spot.sqlite` e `usd-m-futures.sqlite` da auditoria 2.3. Foram reconstituídos
379 estados, com 374 pares adjacentes. Em cada par o delta foi conferido
com a soma assinada das quantidades individuais visíveis entre as recepções,
usando o maior dos dois horários de disponibilidade como corte.

| Mercado | Instrumento | Estados | Pares adjacentes | Pares com trades visíveis |
| --- | --- | ---: | ---: | ---: |
| Spot | BTCUSDT | 49 | 48 | 16 |
| Spot | ETHUSDT | 109 | 108 | 4 |
| USD-M | BTCUSDT | 71 | 69 | 8 |
| USD-M | ETHUSDT | 150 | 149 | 6 |

Nos 340 pares restantes o delta observado ficou ausente. A cobertura do feed é
parcial. Os quatro testes de varredura hipotética verificaram preço e quantidade
do melhor nível de venda, sem execução financeira.

#### Benchmark de isolamento entre instrumentos e revisões

`scripts/benchmark_feature_multiasset.py` verificou o hash do snapshot USD-M
`34a7eab3573b1d46417575a1dd81728f4b14895231f91c4d999a4fb52577228b`.
Soma e média de dois fechamentos de 1m foram recalculadas para BTCUSDT e
ETHUSDT nos cortes registrados 06:39:00.374761 e 06:39:06.232207 UTC em
2026-12-03. O segundo corte revelou conflito no candle de BTCUSDT. Os dois
resultados ficaram indisponíveis para BTC, enquanto ETH permaneceu válido.
São quatro identidades de snapshot distintas. O replay descreve o conteúdo
da cópia congelada e permanece sujeito ao achado temporal do certificado USD-M.

Windows 11 build 26300, Python 3.14.4, Ryzen 9 7900X. Série de quatro
requisições alternadas, repetida 500 vezes por capacidade após aquecimento.
A latência cobre o cálculo em memória. O throughput inclui a comparação de
cada resultado com a referência. Pico residente de 60.719.104 bytes para o
processo completo.

| Capacidade | Acertos / chamadas | p50 / p95 / p99 (ms) | Snapshots conferidos/s | CPU (s) |
| ---: | ---: | --- | ---: | ---: |
| 0 | 0 / 2.000 | 0,1005 / 0,1274 / 0,1804 | 9.126 | 0,21875 |
| 2 | 0 / 2.000 | 0,1012 / 0,1162 / 0,1624 | 9.232 | 0,21875 |
| 4 | 2.000 / 2.000 | 0,0221 / 0,0304 / 0,0409 | 37.344 | 0,046875 |

O gate completo via `.venv/Scripts/python.exe scripts/check.py` passou com
683 testes, Ruff, formato, mypy em 75 arquivos, pip check e validação estática
dos 19 perfis e oito skills. O aceite integrado da F2 segue em aberto.

### Long/short e liquidações vinculados a recibos

As features versionadas long/short e liquidações podem ser recalculadas a partir
de recibos persistidos. As populações, fontes e cronologia são verificadas no
replay. Liquidações preservam cobertura amostral, e janelas sem eventos em um
recibo não vazio mantêm métricas ausentes. Recibos vazios são rejeitados.
Ambos os resultados são restritos a pesquisa. O teste desta integração utilizou
fixtures sintéticas. Falta smoke com recibos reais destas populações e vínculo
ao bundle. O gate completo passou com 692 testes, Ruff, mypy, pip check e
validação estática dos 19 perfis e oito skills.

### Replay real e bundles de populações

O smoke `scripts/smoke_witness_populations.py` observou cópias congeladas de
duas fontes USD-M e persistiu sete recibos para pesquisa. Reproduziu 144
ratios em seis séries de BTCUSDT e ETHUSDT, com média e mediana conferidas, e
duas liquidações amostrais de BTCUSDT com 0,569 BTC e nocional estimado de
32.764,7612 USDT. A amostra ETH não continha liquidações. O relógio público
registrou offset estimado +150,814 ms e incerteza 297,642 ms. O relatório local
tem SHA-256 `086e5a18c6beedacbc07dc0e61e6dc9f9a35e4e4dd076a655ed7e26358042b9d`.
Os sete bundles foram persistidos em
`.artifacts/audit-2.5/witness-populations/bundles.sqlite` e reproduzidos
com seus recibos. O resultado descreve a leitura atual das cópias, sem
qualificar a disponibilidade histórica ou a identidade física da origem.

O gate completo `.venv/Scripts/python.exe scripts/check.py` passou com
696 testes, Ruff, mypy em 77 fontes, pip check e validação estática dos
19 perfis e oito skills. A F2.5 segue em andamento. Permanecem a solução
causal para dados USD-M, integração das demais famílias e o gate integrado F2.

### Cortes lógicos e captura conjunta

`SQLiteFuturesLogicalCutStore` grava uma visão local imutável e sequenciada
em transação com exclusão de escritores. A reprodução exige linhagem,
sequência e digest. Um smoke em cópia do snapshot de ratios BTCUSDT
global_accounts 5m, SHA-256
`f34fa65a397942262ad49eda4f751176ea1dece40c95cdf4bc5094315fbaedd1`,
reproduziu 24 variantes no corte lógico 1, digest
`4725ca294419360645948cfadc7cbac40eee3763bdc57f90a1738a4f95b5f1ff`.
A captura materializa a população integral sob bloqueio de escrita. A sequência
ordena capturas, e o recibo se restringe à visão local no instante da captura.

`observe_futures_populations` captura várias populações com o mesmo relógio,
barreira e transação. Testes sintéticos verificaram escritor concorrente,
salto de relógio, séries duplicadas e adulteração. Ambas as interfaces
permanecem `research_only`. Elas não corrigem a corrida de publicação dos
certificados anteriores nem comprovam UTC, cobertura ou origem física.

Gate `.venv/Scripts/python.exe scripts/check.py` aprovado com 710 testes,
Ruff, mypy em 79 arquivos, pip check e validação estática de perfis e skills.

### Bloqueio de leitura UTC e basis sob captura conjunta

`confirmable_as_of` agora rejeita consultas USD-M enquanto não houver prova
de publicação no corte UTC. A consulta anterior está disponível como
`research_as_of`. Os adaptadores exigem `purpose="research"` e a CLI
exige `--research-only`. Esta alteração é incompatível com chamadas antigas
que pressupunham confirmação histórica.

`WitnessedPriceBasis` calcula basis de mark/index pareados a partir de uma
única captura conjunta, restrita à fonte WebSocket e a resultados de pesquisa.
O smoke real `scripts/smoke_witness_basis.py` conferiu 59 pares BTCUSDT e
59 ETHUSDT, com cálculo independente de basis absoluto e bps. Os recibos locais
estão em `.artifacts/audit-2.5/witness-basis`. O relógio apresentou offset
estimado de +152,963 ms e incerteza de 302,243 ms. Persistem a comprovação UTC
e a identidade da origem.

Gate completo `.venv/Scripts/python.exe scripts/check.py` aprovado com 721
testes, Ruff, mypy em 80 fontes, pip check e validação estática do harness.

### Evidência pós-commit e qualificação UTC

`SQLiteFuturesPublicationStore` instala trilha opt-in para novas inserções.
A trilha é escrita na mesma transação dos dados, e uma conexão independente
captura as linhas após seu commit. O recibo não tem autenticação UTC, não
comprova publicação do próprio recibo e descreve somente as entradas lidas.
Uma declaração de limite superior é condicional e mantém a elegibilidade
`research_only`. A API confirmatória continua bloqueada.

Testes adversariais cobrem commit pendente, rollback, reabertura, objeto
ausente, alteração da representação Decimal e ambas as tabelas. Revisão
independente encontrou reconstrução silenciosa de instalação parcial e
comparação numérica em replay; ambas receberam correções e regressões. A
remoção integral de trilha e linhagem é indistinguível de primeira instalação
sem marcador externo. O smoke em banco temporário inseriu e releu uma observação
real de BTCUSDT global_accounts 5m do snapshot congelado, recibo SHA-256
`c2fc4977775f89e8c481b8cbdc2bcb34dbc5dad8b5c6ad9e813735e798eddd28`.
O instante da nova inserção não altera a disponibilidade histórica original.

Em 2026-12-05, `w32tm /query /status` informou fonte `time.windows.com`,
camada 5, atraso de raiz 0,1502250 s e dispersão de raiz 7,7787545 s.
Não foi demonstrado um limite absoluto UTC autenticado para os marcos.
[RFC 3161](https://www.rfc-editor.org/rfc/rfc3161.html) especifica carimbos
assinados e verificação da assinatura, marca e nonce; a precisão e a política
da autoridade precisam ser verificadas separadamente. Essa é uma alternativa
prospectiva ainda não integrada ou aprovada como fonte.

Gate `.venv/Scripts/python.exe scripts/check.py` passou com 732 testes,
Ruff, mypy em 81 arquivos, pip check e validação estática do harness.

### Decisão sobre a visibilidade UTC USD-M

Em 2026-12-05 o Product Owner aceitou a ausência de prova UTC de visibilidade
histórica como limitação documentada ([ADR 0008](../adr/0008-limitacao-utc-usdm.md)).
O bloqueio confirmatório em código permanece, os resultados USD-M seguem
`research_only` e a alternativa RFC 3161 ficou como item opcional fora do
gate. O fechamento da fase está no [relatório integrado da F2](phase2-integrated.md).
