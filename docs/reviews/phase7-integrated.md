# Gate F7 — Paper Trading

Escopo: 07.1 ([checkpoint](phase7.1-paper-engine.md), `20cb37a` na `main`) e 07.2
([checkpoint](phase7.2-paper-monitoring.md)). Referência: [PAPER.md](../PAPER.md).

| Critério do gate | Evidência |
| --- | --- |
| Paper determinístico sob entradas fixas | duas execuções com as mesmas barras dão os mesmos fingerprints de ledger e simulador (`test_paper`, `test_paper_monitor`); fleet idem |
| Ledger e reconciliação sob falha | morte em 4 pontos de cada unidade, processo morto de fato, reentrega, fora de ordem, lacunas; conta recuperada igual à ininterrupta; journal x checkpoint verificado na abertura |
| Somente paper | `mode` só aceita `paper`; núcleo sem import de rede ou adaptador; varredura de código sem credencial nem rota de ordem; rede só em `live.py`, leitura pública |
| Sem dado de mercado em disco | journal guarda identidade e hash do candle; verificado no smoke e no soak |
| Fail-closed | desconexão, dado velho, série sem dado, book inválido, halt, breaker e reconcile falho bloqueiam decisões; stops e fills seguem |
| Reentrega/idempotência | candle repetido, atrasado, revisado e fora de grade tratados e testados |
| Evidências de execução simulada | smoke de 4 min e soak de 8 min com 2 restarts (quatro contas, Binance pública): contas inalteradas e reconciliadas |
| Estratégias rejeitadas/inconclusivas registradas | `assessment` por conta (`no_activity`, `inconclusive`, `observed`); nunca aprova |

Gate no Windows: Python 3.14.4, Ruff, mypy em 171 arquivos, 1.308 testes, pip check.
Revisão independente (subagente, sem revisor humano) em ambas: 3 bloqueantes corrigidos com
teste (backfill bloqueava a série, série bloqueada sem stops, gêmeo do replay com entrada
diferente da do paper) e os não bloqueantes principais.

## Limites
- Nenhuma estratégia aprovada na F6: toda conta é `exploratory`.
- Janelas reais de minutos, sem posição aberta: nenhuma conclusão sobre estratégias.
- Sem book ao vivo; política de pesquisa `require_book=False` nos smokes.
- Funding atrasado é recusado; checkpoint não grava o hash da ponta do journal.
- Operação contínua exige autorização específica; resultado paper não é resultado real.
