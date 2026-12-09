# Checkpoint 08.2 — Bitcoin on-chain

Estado: `implemented` (sem commit). Referência: [ONCHAIN.md](../ONCHAIN.md).

## Entrega
`quantcore.onchain`: cliente mempool.space, cadeia observada com reorg e leitura as-of,
métricas brutas e derivadas versionadas, qualificação das métricas avançadas (todas
`not_qualified`), eventos para EH-01 e EH-02.

## Evidências
- 12 testes sintéticos: reorgs (irmão obsoleto, ramificação mais longa, reorg de 2 blocos e volta),
  confirmações e status por instante, idempotência, bloco com pai desconhecido, lote atômico,
  intervalos não monotônicos, lag de observação, aritmética de subsídio/halving/retarget,
  cliente (retry, payload malformado), avançadas não qualificadas, eventos.
- Smoke real (mempool.space, 2026-12-09): 60 blocos até a altura 979.436, sem reorg, nenhum
  bloco novo em 100 s de observação; intervalos por header time com média 486 s e 3 não
  positivos em 59; halving a 70.564 blocos (estimativa); quatro halvings históricos lidos como
  amostra descritiva; mempool de 82 mil transações (visão da fonte).

## Revisão independente (subagente, sem revisor humano)
2 bloqueantes corrigidos com teste: observação fora de ordem corrompia o as-of (agora recusada) e um
filho observado antes do pai gerava cadeia incoerente (recusado). Corrigidos também: empate de
altura pelo primeiro inserido, lote do mesmo instante resolvido uma vez, bloco reobservado com
conteúdo diferente vira erro. Limites registrados: altura em vez de trabalho acumulado e custo
O(n) por bloco. A revisão não cobriu metrics, source, events e advanced.

## Pendências
Sem Bitcoin Core; sem fonte qualificada para métricas avançadas; sem coleta contínua; um reorg real
não foi observado (testado só com cadeias sintéticas).
