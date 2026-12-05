# Gate 1.6 — Market Data

Executado em 2026-11-30 sobre a F1.5 em `452a0f2` e a gerência em `ab46708`.
O gerente revisou Spot, Git e evidência legada. Um segundo revisor inspecionou
USD‑M e microestrutura e reproduziu seus cenários em bancos temporários.

## Auditoria do SQLite legado

O SHA-256 do SQLite original e do JSONL correspondeu ao
[manifesto de evidência](../governance/EVIDENCIA-LEGADA.md). O SQLite original
foi aberto em modo imutável e conservou o hash após o trabalho. O comando
`python -m quantcore.market_data.microstructure audit-spot-candles` leu a
cópia em `.artifacts/audit-1.6/market-soak.sqlite3` por símbolo e intervalo,
com `--limit 10000`. O original e a cópia passaram em `integrity_check`.

| Série | Total | Ordem inconsistente | Relógio não qualificado | Provisório |
| --- | ---: | ---: | ---: | ---: |
| BTC/USDT 1s | 3640 | 34 | 3606 | 0 |
| ETH/USDT 1s | 3640 | 34 | 3606 | 0 |
| BTC/USDT 1m | 64 | 0 | 63 | 1 |
| ETH/USDT 1m | 64 | 0 | 63 | 1 |

A consulta SQLite independente confirmou os 68 finais com disponibilidade
anterior ao fechamento. As identidades e classificações foram preservadas
nos quatro JSONL locais da auditoria. Nenhum dos 7.408 registros apresentou
evidência causal pós-commit elegível.

## Achados e fronteira de consumo

- **Spot, bloqueio confirmatório.** Em fixture, um final já certificado
  retornou uma linha em `t1`. Uma divergência gravada em `t2 > t1` reduziu
  para zero o mesmo corte. O filtro de `candle_evidence` usa todos os conflitos
  e a revisão corrente. A correção precisa qualificar o instante de
  conhecimento, restaurar revisões arquivadas no corte e testar queda e retry.
- **Trades de microestrutura, bloqueio confirmatório.** O segundo revisor
  reproduziu a exclusão retroativa em `read_micro` ao ingerir uma divergência
  com `release=None`. O registro de conflito carece de instante de conhecimento.
  Resolver antes de F2.3. As limitações de cobertura individual USD‑M e de
  liquidações amostrais permanecem.
- **USD‑M, subconjunto elegível.** A consulta limita observações pelo recibo
  pós-commit antes de detectar conflito. O segundo revisor reproduziu um
  candle conflitante com falha antes de registrar disponibilidade. O original
  permaneceu no mesmo corte após reabertura e o conflito se aplicou a partir
  do recibo tardio. A regressão automatizada cobre o fluxo com mark price.
  Checkpoints registram presença física. Cobertura causal exige contar as
  aberturas elegíveis por símbolo, intervalo, janela e corte, com verificação
  de lacunas e truncamento.

## Smoke real e gate

No venv do Windows, `python -m quantcore.market_data.futures history --symbol
BTCUSDT --symbol ETHUSDT --hours 1 --dataset ohlcv --db
.artifacts/audit-1.6/usdm-ohlcv.sqlite3` retornou 59 candles por símbolo,
sem páginas vazias. SQLite 3.50.4, `integrity_check=ok`. Para cada série,
59 finais elegíveis e contíguos de 14:40 a 15:39 UTC, janela semiaberta em
2026-11-30. O corte às 15:40:07.843205 UTC retornou todos os 118 finais. Cada
série retornou zero antes de seu recibo. O primeiro e último recibo de cada
série coincidiram em 15:39:03.133524 UTC (BTC) e 15:39:03.939123 UTC (ETH).
A disponibilidade comprova aquisição histórica no dia da coleta.

| Export local em `.artifacts/audit-1.6/` | SHA-256 |
| --- | --- |
| `BTCUSDT-usdm-1m.jsonl` | `e9bb5acfee4ae3b07ac9b9b0aaa091ed81450ab51a30fed26cee11b02cb243b1` |
| `ETHUSDT-usdm-1m.jsonl` | `001591327897e3dd47a75d9e3d91fb3e70974778b7bb3b6df05862c75c09765b` |

O gate `./.venv/Scripts/python.exe scripts/check.py` passou no Python 3.14.4.
Ruff lint e formato, mypy, 196 testes, pip check e verificação estática de
19 perfis e oito skills. Soak, benchmark sustentado e WAL corrigido continuam
pendentes. Os números sintéticos anteriores constam do [baseline](../execution/BASELINE-F1.5.md).

## Decisão

Transição 1.6 verificada para iniciar a F2.1 na branch dependente, com o
smoke limitado aos snapshots de candles finais USD‑M identificados acima.
Bloquear consumo confirmatório de candles Spot e trades de microestrutura
até corrigir e testar o efeito de conflitos tardios. A integração da F1.5 à
`main` permanece pendente por esses achados.
