# F2.3 — Métricas de agressão observada

Validado em 2026-12-01 na branch `codex/orderflow-microstructure-metrics`. O recorte
reutiliza a [entrada causal 2.3](phase2.3-market-data-entry.md), em `2ec079c`,
e mantém o gate integrado da F2.3 em aberto.

O cálculo recebe um instrumento e um feed por chamada. Usa execução
em `[início, fim)` e observa apenas registros com recibo pós-commit
até o corte. A mesma identidade conta uma vez por feed. Conflitos visíveis
e janelas sem registros deixam o bloco de métricas ausente. Um lado
sem agressões pode ter zero observado se a janela contiver evidência.
A cobertura é rotulada como parcial, inclusive quando os IDs observados
são contíguos. Agregados contam registros agregados.

O revisor independente encontrou perda de campos RPI compatíveis e
divergência sem relógio sendo reapresentada com recibo saudável. As
correções guardam o enriquecimento com seu próprio recibo e preservam a
entrega sem relógio quando outra entrega qualificada confirma a divergência.
O revisor repetiu ambos os cenários em SQLite temporário. Consulte
`trade_conflict_status` para verificar quarentena e pendências do ledger ao
preparar insumos. O smoke usa snapshots auditados livres dessas pendências.

O gate `./.venv/Scripts/python.exe scripts/check.py` passou com 421 testes,
Ruff lint e formato, mypy, pip check e validação estática do harness no
Windows com Python 3.14.4.

## Smoke real

`./.venv/Scripts/python.exe scripts/smoke_orderflow.py --snapshot <sqlite>`
confere SHA-256 e verifica contagem, volumes base de compra e venda,
nocional e VWAP com cálculo independente. Janela de execução
2026-11-30 `[19:36:00, 19:36:20)` UTC, corte `19:37:37` UTC.

| Mercado | BTCUSDT, tráfego individual | ETHUSDT, tráfego individual |
| --- | ---: | ---: |
| Spot | 947 | 352 |
| USD‑M | 1.146 | 1.083 |

3.528 observações verificadas, com zero ID faltante entre os IDs individuais
observados dentro dessa janela. Os feeds agregados e as lacunas em janelas
mais amplas constam da [auditoria de entrada](phase2.3-market-data-entry.md).

## Benchmark sintético

`./.venv/Scripts/python.exe tests/benchmark_orderflow.py`, 20 repetições
por tamanho, dados pré-criados, Ryzen 9 7900X, Windows 11, Python 3.14.4.
Tempo por janela em memória. As alocações Python foram medidas em uma
passagem separada da cronometragem.

| Registros | Registros/s | p50 ms | p95 ms | p99 ms | CPU s | Pico alocado B |
| ---: | ---: | ---: | ---: | ---: | ---: | ---: |
| 256 | 32.477 | 7,80 | 8,18 | 8,92 | 0,156 | 339.551 |
| 1.024 | 30.751 | 33,04 | 34,78 | 36,64 | 0,656 | 1.328.026 |
| 4.096 | 27.469 | 153,90 | 172,10 | 177,32 | 2,938 | 5.635.048 |

## Escopo do checkpoint inicial

CVD com reinício e procedência, perfil de volume, métricas estáticas
e dinâmicas do book, estimativa de execução, composição de resultados e
gate integrado da F2.3. A leitura causal e as métricas de trades servem
de base para esses recortes. [Gate integrado](phase2.3-orderflow.md)
