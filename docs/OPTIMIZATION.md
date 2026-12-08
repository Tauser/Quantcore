# Otimização e validação (F6)

Código em `quantcore.optimization` (06.1) e `quantcore.validation` (06.2). Tudo é pesquisa
simulada: nada aprova uma estratégia para dinheiro real, e nenhum dado de mercado é gravado
(os arquivos de log guardam só resultados de experimentos). Decisões em
[ADR 0011](adr/0011-otimizacao-e-validacao.md).

## 06.1 — Busca

- **Espaço** (`space.py`): parâmetros discretos tipados (`int_range`, `decimal_range`, `choices`),
  restrições declarativas (`OrderConstraint`, `ForbiddenCombination`), `grid()` em ordem lexicográfica
  e `sample(n, seed)` sem reposição. Fingerprint do espaço inteiro.
- **Protocolo** (`contracts.SearchProtocol`): espaço, objetivos, orçamento, seed, janelas
  (desenvolvimento, embargo, holdout), modo do dataset e id do avaliador, tudo antes do primeiro trial.
- **Objetivos** (`ObjectiveSpec`): no mínimo três famílias (retorno líquido; risco ou drawdown;
  estabilidade ou custo) e gates duros, incluindo amostra mínima. Sharpe ou retorno isolado não selecionam.
- **Orçamento** (`Budget`): `max_trials` (pontos considerados, inclusive cache), `max_seconds`
  (relógio injetável), `max_failures` e `patience`. O motivo da parada é registrado.
- **Execução** (`search.run_search`): trial isolado (exceção vira registro `failed`, sem traceback),
  semente por trial derivada da identidade, cache por identidade (`TrialLog`, JSONL com hash por linha,
  linha adulterada falha a abertura), tempo, CPU e pico de memória opcional (tracemalloc).
- **Seleção** (`selection.select`): gates, fronteira de Pareto e menor posto médio; vazia sem factível.
- **Comparação** (`compare.compare_methods`): Grid e Random com o mesmo orçamento e dataset, cache
  próprio por método, repetibilidade por seeds. Grid truncado pelo orçamento não é referência.
- **Adaptador** (`adapters.outcome_from_report`): `net_return`, `max_drawdown`, `cost_drag` e
  `closed_trades` de um `ExperimentReport` da F5.3.

## 06.2 — Validação

- **Splits** (`splits.py`): split cronológico e folds rolling/expanding; entre segmentos há
  `label_horizon + embargo` (purging), validações disjuntas, `verify_folds` reconfere tudo.
- **Protocolo** (`protocol.py`): protocolo de busca, layout do walk-forward, universo point-in-time
  (hash), benchmarks, cenários de stress (um a 2x custos ou mais) e critérios de aprovação, congelados
  por hash e momento.
- **Walk-forward** (`walk_forward.py`): busca no treino de cada fold, congela, avalia na validação sob
  o cenário base e cada stress. Fold sem factível permanece como tal.
- **Holdout**: seleção final sobre todo o desenvolvimento, `FrozenSelection` por hash,
  `HoldoutLedger` encadeado e de toque único.
- **Robustez** (`robustness.py`): vizinhança do ponto escolhido (estabilidade), eficiência
  fora/dentro da amostra por dia, p-valor bootstrap com Bonferroni, intervalo sobre dobras, stress,
  grupos de regime e ativo, complexidade.
- **Decisão** (`decision.decide`): 15 checagens `pass/fail/undefined`; qualquer `fail` rejeita,
  qualquer `undefined` deixa inconclusivo, dataset reconstruído nunca aprova.
- **Registry** (`registry.py`): `research`, `candidate`, `approved-for-paper`, `rejected`, com
  evidência por hash do veredito, versões imutáveis e cadeia de hash.

## Limites

- Os testes usam avaliadores sintéticos; o smoke real usa um avaliador de brinquedo (SMA dupla)
  que não é estratégia do QuantCore.
- Sem dado observado e qualificado em volume (só desde 2026-12-06), qualquer verdict real tende a
  inconclusivo; a validação estatística de fato fica para o paper trading.
- Estabilidade de vizinhança depende de os vizinhos terem sido avaliados (Grid completo ou orçamento
  alto); no Random pequeno ela fica `undefined`.
- O isolamento é por processo único (sem subprocesso); o log tem um escritor por arquivo.
