# F2.4 — Smoke de derivativos e acesso de auditoria

2026-12-03, branch `codex/derivatives-quantitative-metrics`.
Uma coleta pública de 60 segundos com a CLI USD‑M gravou BTCUSDT e
ETHUSDT em `.artifacts/audit-2.4/stream.sqlite`. O arquivo passou em
`integrity_check`, SHA-256
`34a7eab3573b1d46417575a1dd81728f4b14895231f91c4d999a4fb52577228b`.

`scripts/smoke_derivatives.py` verificou 59 pares mark/index por ativo
e comparou premium em bps com cálculo Decimal independente. Duas
liquidações observadas de BTC foram conferidas por contagem, preenchimento
acumulado e nocional. O feed de liquidações de ETH ficou silencioso na
amostra. A cobertura de liquidações é amostral.

`audit_series_as_of` retorna todas as variantes persistidas até o corte,
incluindo conflitos, sem o limite da leitura confirmável anterior. Os
testes verificam um conflito antes e depois do recibo. As funções de OI
calculam nocional derivado com preço mark/index anterior, tolerância e
unidades explícitas. Relações de séries verificam alinhamento sem junção
para frente e preservam referências.

Benchmark sintético `tests/benchmark_derivatives.py`, Windows 11,
Python 3.14.4, Ryzen 9 7900X, 10 repetições, OI pré-construído.
Para 128/512/2048 pontos, p50 foi 1,016/4,099/18,167 ms e p95 foi
1,122/5,015/23,276 ms. Pico Python rastreado em execução separada foi
25.760/99.338/416.330 bytes. O benchmark cobre somente OI em memória.

Gate `./.venv/Scripts/python.exe scripts/check.py` passou com 480 testes,
Ruff, mypy, pip check e validação estática do harness. A revisão foi
realizada pelo implementador. Faltam validação real de basis Spot/Futures,
métricas complementares e o gate integrado da F2.4.

## Amostra congelada Spot/Futures

`scripts/smoke_basis_spot.py` conferiu 40 candles BTCUSDT de 1m em
`[2026-12-03 04:00, 04:40)` UTC. A amostra Spot passou em
`integrity_check`, sem conflitos nem revisões no arquivo congelado, e
todos os candles tinham recibo pós-commit. O snapshot Futures também passou
em integridade. O corte foi 2026-12-03 06:43:30.529100 UTC. O script
comparou absoluto e bps com cálculo Decimal independente.

| Banco em `.artifacts/audit-2.4/` | SHA-256 |
| --- | --- |
| `spot.sqlite` | `12528702f5efed45fb4ea16c96b4ea08fc959673ecb3a48e82b872a41ea7a8e5` |
| `basis-futures.sqlite` | `22a5afbfae765399d40504265548eb045acbf63d08610e844de7f79947504c1c` |

O gate subsequente passou com 481 testes. A correção geral da leitura
histórica de conflitos e revisões Spot permanece pendente. Esta evidência
qualifica apenas o snapshot sem conflitos, no corte observado.

As liquidações agora expõem concentração por preço médio de execução, volume
executado sem preço, e estatísticas em janelas não vazias. A concentração
é uma distribuição sobre volumes com preço conhecido. O teste de janela
silenciosa confirma que ela não é tratada como zero. O gate subsequente
passou com 482 testes. O smoke de duas liquidações BTC foi repetido.
