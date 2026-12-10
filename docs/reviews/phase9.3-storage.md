# Checkpoint 09.3 — Persistência, capacidade e recuperação

Estado: `implemented` (sem commit). Referência: [OPERATIONS.md](../OPERATIONS.md).

- **WAL corrigido**: as lojas da F7/F8 ligavam WAL no SQLite 3.50.4 deste PC, versão afetada
  (ADR 0004). Todas usam agora a mesma regra (`quantcore.storage`): DELETE + EXTRA aqui, WAL só em
  versões corrigidas.
- **Benchmark** (2.000 commits, leitor concorrente): DELETE/EXTRA 394 commits/s (p50 2,1 ms, p95 2,9
  ms), WAL/FULL 2.036/s; morte do processo e disco cheio preservaram commits e integridade.
- **Backup/restore/retenção** testados, incluindo manifesto forjado, segredo plantado (recusado) e
  banco em uso. Retenção só lista; apagar exige `--apply` e a sua aprovação.
- **Soak de 1 h** em memória: resultado em `phase9.3-soak.md`.
- Parquet/DuckDB não adotados (sem medição que justifique). Soak de 24 h opcional, não executado.
  68 candles legados sem o original. Sem coletor persistente em produção, retenção de dados de mercado
  não foi exercitada.
