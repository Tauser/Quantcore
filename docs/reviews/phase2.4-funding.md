# F2.4 — Estatísticas de funding

2026-12-03. O recorte calcula taxa, delta, média, desvio populacional,
Z-score, percentil R7 e comprimento da sequência com mesmo sinal. A soma
das taxas é disponibilizada apenas para funding aplicado. Anúncios e
liquidações aplicadas e os tipos Regular e Special são séries distintas.
O corte usa recibos pós-commit e conflitos no mesmo evento são rejeitados.
A soma é de taxas observadas, sem assumir composição ou rendimento de carteira.

No snapshot de [open interest](phase2.4-open-interest.md), foram conferidos
para BTC e ETH 288 amostras de OI e três de funding aplicado por instrumento.
Uma verificação independente em Decimal comparou média, mediana e última
variação do OI e média, mediana e soma do funding. A tolerância absoluta foi
`1e-40` nas médias com expansão periódica. O corte foi
2026-12-03 04:44:15.076933 UTC.

O gate `./.venv/Scripts/python.exe scripts/check.py` passou com 470 testes,
Ruff, mypy, pip check e verificação estática de 19 perfis e oito skills.
O executor revisou a mudança. As regras de fonte e limites da consulta
permanecem registrados na [auditoria de entrada](phase2.4-open-interest.md).
Pareamento anúncio/aplicação, anualização indicativa, correlações e
as demais famílias da F2.4 seguem pendentes.
