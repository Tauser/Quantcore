# F6 — Otimização, walk-forward e Model Registry (checkpoint, revisão, smoke e gate F6)

Prompts: [06.1](../roadmap/prompts/06.1-optimization-search.md) e
[06.2](../roadmap/prompts/06.2-walk-forward.md). Referência: [OPTIMIZATION.md](../OPTIMIZATION.md),
[ADR 0011](../adr/0011-otimizacao-e-validacao.md). Estado: implementado, revisado e com gate aprovado;
publicação pendente de aprovação do usuário.

## Entrega
`quantcore.optimization` (espaço, protocolo, objetivos multifamília com gates, orçamento, Grid/Random,
cache por identidade, log JSONL com hash, seleção por Pareto e posto médio, comparação de métodos) e
`quantcore.validation` (splits com purge/embargo, walk-forward rolling/expanding, seleção congelada,
holdout de toque único com ledger encadeado, robustez, 17 checagens pass/fail/undefined, Model Registry
versionado e encadeado). Sem dependência nova; bayesiana adiada (ADR 0011). Nenhum dado de mercado é gravado.

## Testes
`tests/test_optimization.py` (23) e `tests/test_validation.py` (35), todos sintéticos: espaço e restrições,
determinismo, cache, adulteração de log, falhas isoladas, orçamento, paciência, violação de holdout,
splits e vazamento por rótulo, walk-forward só no treino, holdout único, aprovação, rejeição, inconclusão,
dataset reconstruído, stress, registry e persistência.

## Revisão independente (subagente, sem revisor humano, 2026-12-08)
Quatro bloqueantes, todos corrigidos com teste:
1. Holdout de toque único valia por hash do protocolo; agora por identidade da janela
   (`holdout_id`: dataset, janela, universo, avaliador).
2. `label_horizon` não separava desenvolvimento e holdout; agora o protocolo exige
   `holdout_start - development_end >= label_horizon + embargo`.
3. Folds sem candidato ou com OOS falho sumiam da média; agora o check `fold_coverage` rejeita.
4. Gates de risco só valiam no holdout; agora `oos_gates` em cada validação. Benchmarks e universo
   são referências declaradas para os relatórios da F5.3 e o veredito diz que não avalia excesso sobre eles.
Não bloqueantes corrigidos: holdout do `decide` ancorado no ledger, escrita no disco antes da memória
(ledger e registry), replay do registry confere modelo e evidência, p-valor com piso `2^-n`, cache sem as
métricas exigidas vira miss, janela OOS limitada por baixo, método da busca final conferido, nomes de
métrica duplicados recusados. Abertos: ledger sem lock entre processos e sem âncora externa (truncar o
arquivo apaga o consumo); `frozen_at` informado pelo chamador; objetivos constantes cumprem a regra só
formalmente (n12); mensagem de exceção truncada (120 caracteres) vai ao log.

## Gate e smoke
Gate no Windows (Python 3.14.4): Ruff, formato, mypy em 165 arquivos, 1.293 testes, pip check. Smoke real
(`scripts/smoke_optimization.py`, `.artifacts/phase6/smoke-optimization.json`): BTC Spot 5m reconstruído
(17.568 barras, premissa de 2 s, nunca confirmatório) com SMA dupla de brinquedo, que não é estratégia do
QuantCore. Grid e Random com 12 trials de 64; walk-forward de 4 folds em cerca de 13 s e pico de 1,1 MB;
repetição com o mesmo hash. Veredito: `rejected` (OOS médio negativo, vizinhança instável, holdout negativo).
O resultado mede o harness, não uma estratégia.

## Gate F6
Seleção separada do teste final, sensibilidade e robustez: aprovado **para pesquisa**. Nenhum modelo foi
aprovado. Qualquer alegação exige dados prospectivos observados e qualificados (hoje só desde 2026-12-06).
