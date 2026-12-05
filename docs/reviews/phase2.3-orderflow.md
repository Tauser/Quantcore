# Gate 2.3 — Fluxo observado e book

Validado novamente em 2026-12-03, branch `codex/orderflow-microstructure-metrics`, a partir de
`fc6f478`. Foram verificados seleção e agressão, CVD com reset explícito,
perfil de volume, replay de profundidade, métricas estáticas, mudanças
líquidas, OFI e execução hipotética. O catálogo de métodos v1 fica em
`quantcore.quantitative.orderflow.REGISTRY`.
[Fórmulas e unidades](../QUANTITATIVE_MODELS.md#fluxo-observado-de-trades-v1)

## Revisão científica e gate

Em revisão independente, um estado intermediário com recibo tardio
permitiu que o OFI comparasse dois estados sem adjacência comprovada.
O replay agora preserva o ID do predecessor aplicado e o OFI exige
esse vínculo, inclusive para deltas que avançam vários IDs. A regressão
confirma abstenção no corte anterior e cálculo separado das duas
transições após o recibo.

O gate `./.venv/Scripts/python.exe scripts/check.py` passou com 466 testes,
Ruff lint e formato, mypy, pip check e auditoria estática dos 19 perfis e
oito skills. Os testes cobrem cálculos manuais, RPI, conflitos, gaps,
replay causal, reinício do CVD, desempates do perfil, stale e depth parcial.
O replay reconstrói a mesma cadeia usada pelo processamento incremental
do book. O CVD e o perfil usam cálculo em lote por revisão, sem estado
incremental persistido.

Na primeira execução concorrente em 2026-12-03, o teste de reconexão
`test_book_restarts_after_gap_and_replays_new_snapshot` excedeu o prazo de
quatro segundos. Passou isoladamente e no gate completo executado em seguida
sem carga concorrente. A sensibilidade temporal do teste permanece observada.

## Smoke dos snapshots auditados

`./.venv/Scripts/python.exe scripts/smoke_orderflow.py --snapshot <sqlite>`.
Os dois SHA-256 estão na [auditoria dos insumos](phase2.3-market-data-entry.md).
O smoke conferiu 3.528 trades, contagens, nocional, VWAP e volumes.
Verificou o delta acumulado depois do último reset de cinco segundos e
os totais do perfil em bins analíticos de 1 USDT. No book, reconstituiu
provas de origem e sequência. Cada visualização foi analisada no próprio
recibo usando idade máxima de dez segundos. Os testes sintéticos trazem
as referências independentes de OFI e do preenchimento parcial.

| Mercado e símbolo | Pontos CVD | Bins ocupados | Views do book | Transições OFI | Execuções teóricas conferidas |
| --- | ---: | ---: | ---: | ---: | ---: |
| Spot BTCUSDT | 947 | 14 | 49 | 48 | 1 |
| Spot ETHUSDT | 352 | 2 | 109 | 108 | 1 |
| USD‑M BTCUSDT | 1.146 | 23 | 71 | 69 | 1 |
| USD‑M ETHUSDT | 1.083 | 2 | 150 | 149 | 1 |

## Benchmark sintético

`tests/benchmark_orderflow.py --kind book --repeats 10`, Ryzen 9 7900X,
Windows 11 e Python 3.14.4. Replay e OFI em profundidade pequena, dados
pré-criados. O pico é de alocações rastreadas pelo Python, em rodada
separada da cronometragem.

| Deltas | Deltas/s | p50 ms | p95 ms | p99 ms | CPU s | Pico Python B |
| ---: | ---: | ---: | ---: | ---: | ---: | ---: |
| 64 | 4.019 | 15,53 | 17,37 | 17,37 | 0,141 | 240.100 |
| 256 | 3.603 | 71,77 | 76,63 | 76,63 | 0,703 | 935.714 |
| 1.024 | 2.749 | 370,03 | 490,68 | 490,68 | 3,719 | 3.660.036 |

O [benchmark de trades](phase2.3-trade-flow.md#benchmark-sintético) mede
seleção e agregação. A evidência de book e trades é amostral. Profundidade
visível e preenchimento hipotético descrevem o snapshot e seu corte.

## Decisão

F2.3 verificada para as populações e faixas declaradas. A F2.4 exige
qualificar OI, funding, mark/index, ratios e liquidações observadas.
A auditoria de candles Spot ainda condiciona métricas comparativas que
precisem de OHLCV Spot elegível.
