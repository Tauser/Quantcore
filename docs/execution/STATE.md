# Estado da execução — QUANT CORE

Atualizado em 2026-11-30 (America/Sao_Paulo).

- **Autorização** Fases 2 a 9 em sequência, dentro dos limites do
  [ADR 0007](../adr/0007-governanca-e-execucao.md).
- **Baseline Git** `codex/market-microstructure` em `452a0f2` e `main` em
  `aa36d77` antes da migração. Ambos os hashes confirmados no origin.
- **Gate da migração** `scripts/check.py` no venv do Windows, Python 3.14.4.
  Ruff lint e formato, mypy, 196 testes, pip check e validação estática de 19
  perfis e oito skills aprovados. [Auditoria](../reviews/manager-pack-migration.md)
- **Próxima ação** Executar o gate 1.6. Auditar o SQLite original da F1.3 em
  cópia após comparar o SHA-256. Validar riscos causais e integração da F1.5.
- **Pendências conhecidas** WAL em runtime corrigido, soak prolongado,
  cobertura REST recente de trades USD‑M e gaps observados. O checkpoint da
  [F1.5](BASELINE-F1.5.md) preserva os resultados e limites.

| ID | Estado | Git | Gate e evidência | Pendência |
| --- | --- | --- | --- | --- |
| 00.0–01.4 | integrated | `main` em `aa36d77` no baseline | [Histórico](../PROJECT_STATUS.md) | Limites registrados no histórico |
| 01.5 | verified | `452a0f2` no origin | [Checkpoint](BASELINE-F1.5.md) | Integração com main e transição causal no 1.6 |
| Gerência | verified | Branch de microestrutura | [Auditoria](../reviews/manager-pack-migration.md) | Registro Git separado |
| 01.6 | planned | Depende de F1.5 | [Prompt](../roadmap/prompts/01.6-encerramento-market-data.md) | Primeiro incremento elegível |
| 02.1–09.4 | planned | — | [Índice](../roadmap/INCREMENTOS.md) | Dependências e gates por incremento |
