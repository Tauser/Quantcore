# Gate 2.2 — Indicadores técnicos

2026-11-30, branch `codex/technical-indicators`, a partir de `6177554`.
O registro v1 cobre 44 IDs nas quatro famílias, incluindo os
[indicadores iniciais](phase2.2-moving-averages.md).
[Fórmulas e convenções](../QUANTITATIVE_MODELS.md#tendência-momentum-volatilidade-e-volume)

Dois especialistas implementaram e testaram tendência e volatilidade. O
gerente implementou momentum, volume e integração. O revisor independente
reproduziu dois problemas antes do fechamento:

- VWAP contabilizava cotação incompatível com base zero e podia sair da
  faixa observada. O modo exato agora verifica giro, faixa e volume de cada
  candle. O teste de regressão exige abstenção.
- Pré-arredondar o preço típico eliminava uma diferença de `1e-61` dentro
  do contrato. MFI e CCI agora preservam o intermediário racional. Os
  testes confirmam os resultados independentes 100 e 200/3.

## Gate

`./.venv/Scripts/python.exe scripts/check.py` passou no Windows com Python
3.14.4. Ruff lint e formato, mypy, 406 testes, pip check e validação
estática de 19 perfis e oito skills. Há casos manuais das quatro famílias,
fronteiras de domínio, warm-up, independência do corte nas projeções e
paridade de lote e incremental para os 44 IDs pela interface pública.
O benchmark sintético repetido para MACD, com 256 candles, mediu
4.387 atualizações/s e p95 de 386,7 µs no Ryzen 9 7900X. O pico de
alocações Python foi 130.112 B e o tempo de CPU foi 0,063 s. O motor
recalcula prefixos e a medição cobre apenas a carga local especificada.

## Smoke real

`./.venv/Scripts/python.exe scripts/smoke_indicators.py --snapshot <jsonl>`
comparou SMA, EMA, ATR e VWAP móvel de três candles com fórmulas
independentes no corte 2026-11-30 15:40:07.843205 UTC. Usou snapshots
USD‑M de [BTCUSDT e ETHUSDT auditados no gate 1.6](phase1.6-market-data.md#smoke-real-e-gate).
Cada ativo produziu 227 resultados validados em 59 candles de 1m e 35
resultados em 11 agregados completos de 5m, total de 524. Verificou a
semente, o aquecimento e os valores no corte com tolerância de `1e-40`.

## Decisão

F2.2 verificada. A entrada da F2.3 requer evidência point-in-time de
conflitos e cobertura própria de trades e book. Para trades, a auditoria
1.6 reproduziu exclusão retroativa. O bloqueio não invalida candles USD‑M
já qualificados para a F2.2.
