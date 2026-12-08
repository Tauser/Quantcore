# F5.2 — Simulador de execução, custos e carteira histórica (checkpoint, revisão e smoke)

Prompt: [05.2-execution-simulator.md](../roadmap/prompts/05.2-execution-simulator.md).
Estado: `verified` para pesquisa (ver [Decisão](#decisão)). Sem execução financeira:
nenhuma ordem existe fora do simulador. Referência técnica: [EXECUTION.md](../EXECUTION.md).

## Escopo entregue

Pacote novo `src/quantcore/execution`, sem API, adaptadores de rede ou serviços externos.

- `model.py`: `ExecutionModel` v1 (latência, taxas, meio spread, slippage, impacto,
  participação, penetração do limit, política intrabar, margem) com fingerprint.
- `orders.py`: ordens market/limit/stop (reduce-only, OCO, pai/filho), eventos, relatórios
  e fills; status e motivos de vocabulário fechado.
- `ledger.py`: caixa, posição líquida, custo médio, PnL realizado/não realizado, taxas,
  funding, margem simulada, liquidação modelada, ledger idempotente e `reconcile()`.
- `simulator.py`: avanço vela a vela com latência, corrida de cancelamento, fila
  desconhecida, participação compartilhada, book visível só como limite, vela ambígua
  resolvida contra a carteira e aprovação de risco obrigatória.
- `links.py`: `bracket_from_decision`, `BarFeed` (replay 05.1) e `run_sensitivity`.

## Testes

52 testes sintéticos em `tests/test_execution.py`, incluindo um teste de propriedades
(Hypothesis) com fluxos aleatórios em spot e margem que exige reconciliação, caixa spot
não negativo e quantidades coerentes. Cobrem fills e ausência de fill, gaps, ordens que
cruzam o mercado (limit executável e self-cross), tick/lote/mínimos, custos exatos,
funding, margem e liquidação, limites de caixa, aprovação de risco, idempotência,
causalidade do relógio, reprodução e sensibilidade intrabar.

## Revisão independente

Subagente em sessão separada, sem revisor humano, em 2026-12-08, com reprodução dos
achados. Três bloqueantes, todos corrigidos com teste:

- **B1** ordem reduce-only que citava a aprovação devolvia ao cancelar uma cota que nunca
  consumiu; uma segunda entrada passava do aprovado. Agora a cota reservada é registrada
  por ordem.
- **B2** fill parcial de uma perna do OCO cancelava a outra e deixava a posição restante
  sem proteção. Agora o irmão só é cancelado com a perna totalmente preenchida.
- **B3** o teto de caixa/margem era dimensionado no preço de referência, mas o fill é
  cobrado com spread, slippage e impacto: a compra levantava `LedgerError` no meio de uma
  vela. Agora o fill encolhe até caber ao preço com custos, e a margem desconta a perda
  imediata de pagar acima do mark.

Não bloqueantes corrigidos: liquidação passa a testar a mecha adversa da vela (política
`adverse`); aprovação só vale a partir de `decision.as_of`; `reconcile` compara custo
médio, quantidade e abertura com o replay; a idempotência de fills e de funding confere
todos os campos e funding repetido devolve o lançamento original; um segundo cancelamento
não adia o primeiro.

Documentados, não corrigidos: limit executável preenche ao próprio preço mesmo que esteja
fora da faixa da vela (conservador, preço que pode não ter existido); a identidade
`equity = inicial + realizado + não realizado − taxas` em ativos tem deriva da ordem de
1e-12 por unidade pelo arredondamento do custo médio; `min_notional` de market sem mark
não é checado; book sem limite de idade; liquidação multiativo usa a última marca de
cada instrumento, e só a série da vela recebe o extremo adverso.

## Smoke

`scripts/smoke_execution.py` sobre o dataset reconstruído congelado pela F5.1 (Binance
Spot 5m, cinco símbolos, premissa de 2 s; nunca confirmatório). Saída em
`.artifacts/phase5.2/smoke-execution.json` (sha256 `6a76e866…`). 336 cortes horários
(2026-11-21 a 2026-12-04), caixa de 10.000 USDT, ledger do próprio simulador alimentando o
Risk Engine, com a política de pesquisa sem book. Um cenário por entrada:

| Cenário | Entradas | Saídas (stop/alvo) | Taxas | Slippage vs referência | Realizado |
| --- | --- | --- | --- | --- | --- |
| limit, adverso | 9 (1 expirou) | 5 / 4 | 18,00 | 5,13 | +5,08 |
| market, adverso | 10 | 6 / 4 | 19,98 | 16,61 | −34,62 |
| market, favorável | 10 | 6 / 4 | 19,98 | 16,61 | −34,62 |

- Dos 1.393 sinais, a maioria foi rejeitada pelo risco (`short_not_permitted` em spot e
  `reward_to_risk`); 10 foram reduzidos por `instrument_exposure`.
- Todos os ledgers reconciliam, duas execuções dão o mesmo fingerprint e nenhum fill
  ocorre antes da ativação da ordem.
- A sensibilidade intrabar deu spread zero: nenhuma vela da amostra tocou stop e alvo ao
  mesmo tempo. Isso mede a amostra, não elimina a incerteza, que os testes exercitam.
- Com entrada a mercado, 2 de 10 trades perderam mais que o orçamento de risco (até
  1,16×). A política padrão orça custos menores que o simulador (taxa mais slippage de
  0,15% por lado, contra taxa, meio spread, slippage e impacto), então o orçamento do
  Risk Engine subestima o custo simulado. Isso é um achado, não um erro corrigido.
- O dataset é de pesquisa: os números acima não medem desempenho nem eficácia.

## Gate de código

`python scripts/check.py` no venv do Windows (Python 3.14.4) em 2026-12-08: validação do
projeto, Ruff lint e formato, mypy em 136 arquivos, 1.137 testes (1.097 sem os `utc_*`
não rastreados) e pip check passaram.

## Limitações e pendências

- Tick, lote, taxas e meio spread são premissas declaradas, não lidas da venue.
- O simulador só usa candles; trades, book e funding reais ficam para uma fase com dados.
- Fills têm resolução de vela: um market decidido na disponibilidade de uma vela só
  preenche na abertura da vela seguinte à que já começou.
- Alinhar o custo da política de risco ao do simulador (achado do smoke).
- Netting e redução de posição acima do limite (pendências da 04.3) seguem abertos.

## Decisão

Critérios de aceite cumpridos: execução causal com custos e incerteza explícitos, ledger
consistente e reconciliado, risco integrado e nenhuma chamada real de trading. A revisão
não deixou bloqueante pendente. A 05.2 fica `verified` para pesquisa.
