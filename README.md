# QUANT CORE

Backend modular de pesquisa quantitativa para criptomoedas. A fundação fornece
contratos, configuração, logs e API de saúde. A Fase 1.1 adiciona coleta REST pública
da Binance Spot e persistência local de OHLCV. Veja [status](docs/PROJECT_STATUS.md).

## Preparar e validar

Python **3.14**, validado com 3.14.4 no Windows. No PowerShell, na raiz:

```powershell
# Use o caminho do seu Python 3.14 em outra máquina.
& 'C:\Users\Tauser\AppData\Local\Python\pythoncore-3.14-64\python.exe' -m venv .venv
.\.venv\Scripts\python.exe -m pip install --index-url https://pypi.org/simple -r requirements-dev.lock
.\.venv\Scripts\python.exe scripts/install_local.py
.\.venv\Scripts\python.exe scripts/check.py
```

Não é necessário ativar o venv ou alterar execution policy. Em Linux, use
`python3.14 -m venv .venv` e `.venv/bin/python`; plataforma ainda não validada.
O lock fixa versões diretas e transitivas resolvidas no Windows, sem hashes de
artefatos. Atualizações exigem nova validação.

## Executar localmente

```powershell
$env:QUANTCORE_LOG_LEVEL = 'INFO'
.\.venv\Scripts\python.exe -m uvicorn quantcore.api:create_app --factory --host 127.0.0.1 --port 8000 --no-access-log
```

Em outro terminal:

```powershell
Invoke-RestMethod http://127.0.0.1:8000/api/v1/health
Invoke-RestMethod http://127.0.0.1:8000/api/v1/openapi.json
```

Health verifica apenas resposta da aplicação. Swagger/ReDoc desabilitados.
`.env.example` é referência: a aplicação lê o ambiente do processo, não carrega .env.
Não há autenticação nesta fundação; manter o serviço em loopback.

## Coletar Binance Spot

Os comandos abaixo consultam dados públicos da Binance e usam timestamps UTC.
O backfill aceita o símbolo nativo ou `BASE/QUOTE` e coleta aberturas em
`[start, end)`. O intervalo mensal `1M` exige um contrato de calendário futuro.

```powershell
.\.venv\Scripts\python.exe -m quantcore.market_data symbols
.\.venv\Scripts\python.exe -m quantcore.market_data backfill BTC/USDT 1m --start 2024-01-01T00:00:00Z --end 2024-01-01T00:05:00Z --database data/market.sqlite3
.\.venv\Scripts\python.exe scripts/smoke_binance.py
```

O relatório JSON informa lacunas de candles fechados e se falta o último candle
fechado esperado no recorte (`stale`). Sem janela fechada esperada, `stale` é
`null`. Intervalos anteriores à listagem também podem produzir lacunas.
Cada página é gravada em uma transação. Em caso de interrupção, repita o recorte
para preservar as páginas já gravadas e completar a coleta. Um conflito entre
velas finais interrompe a página e preserva o dado existente.

Timeout, tentativas, backoff e peso local por minuto são configurados pelas
variáveis `QUANTCORE_BINANCE_*` da [.env.example](.env.example). O limite local é
compartilhado pelos clientes REST no processo. A Binance contabiliza o peso por IP.

### Coleta contínua

```powershell
.\.venv\Scripts\python.exe -m quantcore.market_data stream --symbol BTC/USDT --symbol ETH/USDT --interval 1m --interval 5m --database data/market.sqlite3
.\.venv\Scripts\python.exe -m quantcore.market_data stream --help
.\.venv\Scripts\python.exe scripts/smoke_binance_stream.py
```

Cada símbolo é combinado com cada intervalo. O coletor assina o WebSocket antes
do backfill, mantém a série atualizada no SQLite e recupera candles fechados
via REST. O banco da Fase 1.1 é migrado na primeira abertura. Use Ctrl+C para
fechar a conexão e drenar a fila já aceita. Em ambientes que entregam SIGTERM
ao Python, o sinal também inicia o encerramento gracioso.

`--reconnect-initial` e `--reconnect-max` controlam o backoff.
`--queue-size`, `--frame-queue` e `--queue-timeout` limitam os buffers e a
espera sob saturação. `--receive-timeout` controla a detecção de inatividade.
`--supervision-interval` controla a espera entre ciclos de recuperação.
`--initial-candles` define a retrospectiva inicial e
`--rest-settle-seconds` define a espera mínima para candidatos REST a final.
`--clock-*` configura sondagem, incerteza, offset e detecção de saltos.
`--series-silence` controla a detecção de silêncio por série. Os smokes
públicos exigem rede. [Contrato operacional](docs/DATA_CONTRACTS.md#status-operacional-da-coleta-spot)

### Verificar estabilidade e recuperação

```powershell
.\.venv\Scripts\python.exe tests/benchmark_market_data.py
.\.venv\Scripts\python.exe -m pytest tests/test_market_data_reliability.py tests/test_binance_streaming.py
.\.venv\Scripts\python.exe scripts/smoke_binance_stream.py
.\.venv\Scripts\python.exe -m quantcore.market_data stream --symbol BTC/USDT --symbol ETH/USDT --interval 1s --interval 1m --duration 3600 --database data/market-soak.sqlite3 2> market-soak.jsonl
```

- O benchmark usa 40 rodadas de finais sintéticos em 10, 25, 50 e 100 séries.
  Aprova quando todos os eventos têm linha única, a fila drena dentro da
  capacidade, a integridade SQLite retorna `ok` e não há perdas, falhas de
  persistência ou reconexões. O JSON registra CPU, RSS, filas, throughput e
  percentis de latência até o commit. `--streams`, `--rounds` e `--queue`
  permitem repetir com recortes específicos.
- Os testes de falhas usam bancos temporários e verificam reconexões sucessivas,
  saturação, salto de relógio, falha temporária do SQLite e recuperação após
  término abrupto de um subprocesso com transação em andamento.
- O smoke público usa banco descartável. Cada série deve persistir pelo menos
  um final de cada transporte, com chaves únicas e `PRAGMA integrity_check` em
  `ok`. O comando aceita símbolos e intervalos repetidos.
- Para a operação prolongada, compare snapshots JSON durante o período e após
  o encerramento. O aceite local exige recepção em todas as séries, fila drenada
  e zero falhas de persistência. Para uma série ser considerada íntegra, o
  snapshot precisa ter zero gaps pendentes e zero conflitos. Uma degradação
  do relógio deve ter causa registrada. A retomada com o mesmo banco deve
  preservar os checkpoints e a integridade SQLite. [Evidências](docs/PROJECT_STATUS.md#fase-13--market-data-reliability)

## Organização

- `src/quantcore/`: pacote instalável; domínio independente da API.
- `tests/`: testes isolados com dados sintéticos identificados.
- `scripts/`: gates e validação/geração dos perfis.
- `.codex/agents/` e `agents/catalog.json`: 19 perfis versionados.
- `skills/`: oito workflows que cobrem as áreas do prompt.
- `docs/`: requisitos, arquitetura, ADRs, backlog e evidências.

Gates guardam saídas em `.artifacts/checks.json` (não versionado). Motores futuros
serão criados nas fases correspondentes. Consulte [arquitetura](docs/ARCHITECTURE.md),
[roadmap](docs/ROADMAP.md), [agentes](docs/AGENT_REGISTRY.md) e [validação](docs/VALIDATION.md).
