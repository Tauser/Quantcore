# F2.4 — Basis, ratios e liquidações observadas

2026-12-03. Recorte implementado e revisado pelo coordenador.

Basis pontual compara séries de mesma identidade e unidade, com corte
de disponibilidade, tolerância explícita e vedação de junção para frente.
Os resultados carregam referências, absoluto, percentual e bps. A série
de basis oferece média, desvio populacional, mudança, Z-score e percentil.
O consumo confirmatório de candles Spot continua sujeito ao bloqueio da
[auditoria 1.6](phase1.6-market-data.md).

Ratios de contas globais, contas principais e posições principais são
processados separadamente por instrumento, período e corte. A comparação
de populações exige o mesmo evento e corte. As frações publicadas são
preservadas e não representam necessariamente posições nocionais.

Liquidações preservam cobertura amostral, lado da ordem, quantidade original,
último preenchimento e acumulado. O nocional derivado usa preço médio
publicado. Registros idênticos são deduplicados, sem afirmar identidade
global de ordens. Janela sem evento não produz volumes zero.

Coleta pública de duas horas para BTCUSDT e ETHUSDT, nas três populações
de ratios, retornou 24 amostras por série. O SQLite passou em
`integrity_check`. A média de cada uma das seis séries foi conferida
independentemente com Decimal e tolerância `1e-40` no corte
2026-12-03 06:35:15.152736 UTC. Banco local
`.artifacts/audit-2.4/ratios.sqlite`, SHA-256
`f34fa65a397942262ad49eda4f751176ea1dece40c95cdf4bc5094315fbaedd1`.
Basis e liquidações tiveram testes sintéticos, sem smoke real neste recorte.

Gate `./.venv/Scripts/python.exe scripts/check.py` passou com 478 testes,
Ruff, mypy, pip check e validação estática dos 19 perfis e oito skills.
Persistem validação real de basis e liquidações, métricas complementares,
benchmarks e gate integrado.
