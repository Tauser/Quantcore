# Checkpoint 08.1 — Global Macro Intelligence

Estado: `implemented` (sem commit). Referência: [MACRO.md](../MACRO.md).

## Entrega
`quantcore.macro`: cliente FRED/ALFRED, store SQLite com vintages, qualificação por dataset,
leituras point-in-time, mudanças, surpresa condicionada a consenso anterior, calendário de
releases, associação com retornos e eventos para o EH-04.

## Evidências
- Testes sintéticos (16): paginação e vintages, retry, chave nunca exposta, store idempotente
  e atômico, revisão invisível antes da vintage, ausente nunca preenchido, surpresa com consenso
  futuro recusada, releases retrospectivos, mercado fechado, qualificação.
- Smoke real na FRED (2026-12-09, desde 2016): 9 datasets `qualified`, 4 `qualified_proxy`,
  1 `unavailable` (ouro LBMA). CPI, payroll e desemprego com 130+ vintages; payroll teve 130 de
  131 períodos revisados desde o primeiro release; leitura as-of de 6 meses atrás reproduzível.
  Calendário: releases 10 (CPI) e 50 (emprego) coletados, todos retrospectivos; próximo CPI
  listado para 2026-12-10. Associação payroll x S&P 500 (n=120, r≈-0,01): descritiva, sem
  causalidade. 30 requisições.

## Revisão independente (subagente, sem revisor humano)
1 bloqueante corrigido com teste: consenso divulgado no dia do release, depois do anúncio, era aceito
(agora só vale o anterior ao início do dia da vintage). Corrigidos também: fuso do cutoff, yoy só no
mesmo período do ano anterior, série não revisora que a fonte reescreve vira `unqualified` sem
abortar, logger httpx em WARNING (a chave vai na URL), parser do `.env` com aspas. Sem vazamento da
chave encontrado.

## Pendências
`occurred` é "o dia passou" (sem confirmar chegada do dado nem remarcação); `collected_at` por série;
`forward_return` sem limite de defasagem; `Consensus` sem checagem de unidade.

## Pendências anteriores
Consenso inexistente (surpresa real indisponível); BLS direto e releases oficiais; direitos dos
índices; calendário sem histórico point-in-time (coleta começa agora).
