# F2.3 — Entrada de dados de microestrutura

2026-11-30, branch `codex/orderflow-microstructure-metrics`, baseada na
[F2.2 verificada](phase2.2-technical-indicators.md) em `f81c063`.

## Correção causal

O ledger de conflitos mantém a divergência e seu recibo pós-commit em
transações separadas. Uma divergência nova só afeta a consulta no corte
do recibo ou posterior. Com falha antes do recibo, a gravação permanece
pendente para auditoria e retry da mesma divergência qualificada.
O retry respeita o maior timestamp de pré-commit conhecido. Divergências
originariamente sem relógio qualificado permanecem fisicamente pendentes.
A migração é aditiva no SQLite v3. Registros legados sem instante verificável
permanecem em quarentena em todos os cortes.

As regressões de corte, reabertura, concorrência, idempotência e legado
passaram no gate `./.venv/Scripts/python.exe scripts/check.py` com
413 testes, Ruff, mypy, pip check e validação estática do harness.
O coordenador revisou a correção e repetiu o gate e a auditoria.

## Coleta e replay

`python -m quantcore.market_data.microstructure collect --market <mercado>
--symbol BTCUSDT --symbol ETHUSDT --seconds 25 --depth 100 --db <snapshot>`
para Spot e USD‑M. O script `scripts/audit_microstructure.py` copiou os
bancos, verificou `integrity_check` e fez leituras paginadas no corte
2026-11-30 19:37:37 UTC. As amostras REST anteriores à coleta mantiveram a
disponibilidade da aquisição. O replay do book reconstituiu snapshots e
deltas pelo protocolo de cada mercado e comparou os estados registrados.

| Mercado e símbolo | Trades individuais e IDs faltantes internos | Agregados e IDs faltantes internos | Estados de book reconstituídos |
| --- | --- | --- | ---: |
| Spot BTCUSDT | 2.862 / 512 | 1.668 / 512 | 49 |
| Spot ETHUSDT | 1.451 / 0 | 1.113 / 6 | 109 |
| USD‑M BTCUSDT | 2.403 / 1 | 1.427 / 123 | 71 |
| USD‑M ETHUSDT | 2.002 / 0 | 1.238 / 49 | 150 |

Total de 379 estados reconstruídos, zero erro de cadeia e zero estado
sem prova no corte. As observações de trades lidas coincidiram com os
registros físicos da coleta nesses feeds e houve zero conflito registrado.
Metadados RPI estavam presentes nas observações USD‑M e ausentes em Spot.
Os feeds mantêm populações separadas. Lacunas entre IDs são diagnósticos
do intervalo observado e não medem cobertura das fronteiras da janela.

| Snapshot local em `.artifacts/audit-2.3/` | SHA-256 |
| --- | --- |
| `spot.sqlite` | `a744b708f97fb3d0e5ac00fb74b7b7062094afd3c01397240b7edcb4e2d50b71` |
| `usd-m-futures.sqlite` | `c6fc647864d05d0360ae6f8e491375ae98ceb3359324a90d234209f6939c92d2` |

[Spot WebSocket](https://developers.binance.com/docs/binance-spot-api-docs/web-socket-streams) ·
[Sequência de book USD‑M](https://developers.binance.com/docs/derivatives/usds-margined-futures/websocket-market-streams/How-to-manage-a-local-order-book-correctly)

## Benchmark e decisão

`tests/benchmark_microstructure.py --events 12000 --batch 256 --queue 1024
--repeats 1`, sintético em SQLite 3.50.4 DELETE no Windows, Ryzen 9 7900X.
984,12 eventos/s, 51,61 MiB de pico RSS, 7,94% de um núcleo. Latências
de persistência p50/p95/p99 de 238,953/315,904/550,564 ms e de fila de
994,589/1260,123/1285,805 ms. Mede ingestão local, não cobertura de mercado.

Entrada habilitada para métricas observadas em amostras qualificadas. A
cobertura econômica permanece parcial e o book é restrito à faixa visível.
Um consumidor confirmatório deve verificar pendências e conflitos
externamente ao filtro temporal da leitura. A correção se aplica a trades
individuais e agregados; o problema de revisão histórica dos candles Spot
continua registrado na [auditoria 1.6](phase1.6-market-data.md).
