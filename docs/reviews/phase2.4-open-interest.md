# F2.4 — Primeiro recorte de open interest

2026-12-03, branch `codex/derivatives-quantitative-metrics`, base `3608ce2`.
O gerente implementou e revisou o recorte. A F2.4 permanece em andamento.

O cálculo recebe uma única série de open interest por instrumento e período.
Aplica o corte aos recibos pós-commit, rejeita valores divergentes para o
mesmo evento e preserva o nocional publicado quando disponível. Calcula
quantidade base, variação absoluta e percentual, variação desde a primeira
observação, média, Z-score populacional e percentil R7 configurado. Uma
amostra constante não produz Z-score. Zero anterior deixa a variação
percentual ausente. Não deduz posições long ou short.

O chamador deve fornecer o conjunto completo de revisões relevantes e
qualificar cobertura, período e lacunas. A consulta SQLite `confirmable_as_of`
filtra conflitos e tem limite de linhas, portanto sua saída isolada não
comprova a ausência de conflitos ou truncamento.

Gate `./.venv/Scripts/python.exe scripts/check.py` passou com 468 testes,
Ruff, mypy, pip check e validação estática de 19 perfis e oito skills.

Coleta pública em 2026-12-03 com `python -m quantcore.market_data.futures
history --symbol BTCUSDT --symbol ETHUSDT --hours 24 --dataset open_interest
--dataset funding --snapshots --db .artifacts/audit-2.4/usdm.sqlite`.
Cada ativo retornou 288 amostras de OI de 5m, três funding e três snapshots.
No corte 04:44:15.076933 UTC, as 288 observações de OI de cada ativo
estavam disponíveis, de 2026-12-02 04:45 até 2026-12-03 04:40 UTC, sem
lacuna interna. SQLite `integrity_check=ok`. Os resultados calculados
foram exercitados sobre a amostra, sem comparação numérica independente
de cada métrica. SHA-256 do banco local
`f79cbcc296da6cd566811177bf953155e2b8e7f2c79ed323d37195a4a90658e7`.

O recorte seguinte acrescentou validação independente de três estatísticas
do OI e estatísticas básicas de funding. [Validação](phase2.4-funding.md)
Restam correlações e funding complementar. Basis Spot depende
da qualificação dos candles Spot. Restam ratios, liquidações e benchmark.
