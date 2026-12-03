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
