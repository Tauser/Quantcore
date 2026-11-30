# Estado da execução — QUANT CORE

Atualizado em 2026-11-30 (America/Sao_Paulo).

- **Autorização** Fases 2 a 9 em sequência, dentro dos limites do
  [ADR 0007](../adr/0007-governanca-e-execucao.md).
- **Baseline Git** `codex/market-microstructure` em `452a0f2` e `main` em
  `aa36d77` antes da migração. Ambos os hashes confirmados no origin.
- **Gate da migração** `scripts/check.py` no venv do Windows, Python 3.14.4.
  Ruff lint e formato, mypy, 196 testes, pip check e validação estática de 19
  perfis e oito skills aprovados. [Auditoria](../reviews/manager-pack-migration.md)
- **Próxima ação** Iniciar 2.1 pelos contratos quantitativos e pelo registro
  de métricas, com candles finais USD‑M como primeiro insumo real.
- **Gate 1.6** Verificado para transição restrita. Confirmados 68 candles
  legados fora de ordem e 118 candles USD‑M elegíveis no smoke. Os candles
  Spot e trades de microestrutura ficam bloqueados para consumo confirmatório
  até corrigir conflitos tardios. [Auditoria](../reviews/phase1.6-market-data.md)
- **Pendências conhecidas** WAL em runtime corrigido, soak prolongado,
  cobertura REST recente de trades USD‑M e gaps observados. O checkpoint da
  [F1.5](BASELINE-F1.5.md) preserva os resultados e limites.

| ID | Estado | Git | Gate e evidência | Pendência |
| --- | --- | --- | --- | --- |
| 00.0–01.4 | integrated | `main` em `aa36d77` no baseline | [Histórico](../PROJECT_STATUS.md) | Limites registrados no histórico |
| 01.5 | verified | `452a0f2` no origin | [Checkpoint](BASELINE-F1.5.md) | Integração com main pendente após auditoria causal |
| Gerência | verified | `ab46708` no origin | [Auditoria](../reviews/manager-pack-migration.md) | Pasta original apta para remoção |
| 01.6 | verified (transição restrita) | Branch de microestrutura | [Auditoria](../reviews/phase1.6-market-data.md) | Consumo confirmatório limitado a USD‑M final qualificado |
| 02.1 | planned | Depende da transição 1.6 | [Quantitative Foundation](../roadmap/prompts/02.1-quantitative-foundation.md) | Próximo incremento elegível |
| 02.2–09.4 | planned | — | [Índice](../roadmap/INCREMENTOS.md) | Dependências e gates por incremento |
