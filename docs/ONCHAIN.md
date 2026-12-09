# Bitcoin on-chain — cadeia, mempool e métricas (F8.2)

Pacote `quantcore.onchain`. Fonte qualificada: **mempool.space** (API pública, sem chave),
somente leitura. É a visão de um explorador sobre o seu conjunto de nós: o mempool dele **não é
global** e a lista de blocos reflete o tip dele. Bitcoin Core próprio fica como alternativa
futura (exige nó completo). A cadeia observada fica num SQLite local (`data/onchain`, ignorado
pelo Git).

| Módulo | Conteúdo |
| --- | --- |
| `contracts.py` | `BlockHeader`, `ObservedBlock`, `Reorg`; três tempos nunca misturados: **header time** (escrito pelo minerador), **median time** e **primeira observação local** |
| `source.py` | cliente mempool.space: blocos, tip, dificuldade, taxas, mempool; espaçamento, retry, erros sem a requisição |
| `chain.py` | `ChainStore`: cadeia canônica observada, reorg, status e confirmações **as-of**, atômico e idempotente |
| `metrics.py` | subsídio, halving, intervalos por header time, lag de observação, estimativa de hashrate, progresso do retarget, taxas/mempool (v1) |
| `advanced.py` | métricas avançadas: todas `not_qualified`, com o que cada uma exigiria; candidatos pagos só registrados |
| `events.py` | eventos de bloco (EH-01) e de halving (EH-02), com instante = observação e nota de amostra |

## Regras

- Só a **observação** diz quando um consumidor podia saber de um bloco. O header time pode
  repetir ou voltar no tempo (visto no smoke: 3 de 59 intervalos não positivos).
- Cadeia canônica = a que termina no melhor tip (maior altura; empate, o primeiro observado). Um
  bloco concorrente fica `orphaned` até uma ramificação mais longa vencer; então registra-se o
  `Reorg` (altura do fork, profundidade, tips). Status e confirmações são respondidos para um
  instante: um bloco foi `canonical` até ser visto como órfão. Uma volta à ramificação antiga
  também fica no log.
- Bloco com pai desconhecido é **recusado**, nunca ligado por palpite; lote com erro não deixa
  nada.
- Hashrate é estimativa (`dificuldade × 2^32 / 600`); o intervalo médio de 10 min não fecha um
  bloco ou o halving em horário fixo; taxas e mempool levam o escopo `source_node_view_not_global`.
- Nada infere movimento de preço por bloco. Halvings são 4: amostra descritiva apenas.

## Métricas avançadas (qualificação)

Fluxos de mineradores e exchanges, reservas, MVRV, SOPR, NUPL, Realized Price e HODL Waves
exigem UTXO set com altura de criação, histórico de saídas gastas, preço na criação e, para
fluxos e reservas, rótulos de entidade. Nenhuma fonte gratuita com licença e rótulos
verificados foi qualificada e o cálculo próprio exigiria nó completo e evidência de entidades:
todas ficam `not_qualified`, sem valor e sem rótulo. Glassnode e CryptoQuant estão registradas como
candidatas pagas, **não contratadas**, com preços e termos não verificados.

## Limites do `ChainStore`

- Observações só avançam no tempo, um filho nunca é observado antes do pai e um mesmo hash
  reobservado com conteúdo diferente é erro. Um lote com o mesmo instante é resolvido uma vez
  (estado final), sem reorgs intermediários; empate de altura vai ao primeiro inserido.
- O melhor tip é o de maior **altura**, não o de maior trabalho acumulado: cruzando um retarget
  isso pode divergir do consenso. Ancestrais do primeiro bloco armazenado não podem ser
  adicionados. O settle percorre a cadeia inteira: feito para janelas, não para o backfill de
  toda a história.

## Limites

- Cobertura de um explorador; blocos backfillados têm lag de observação sem significado (só o
  lag de blocos vistos ao vivo vale).
- Sem Bitcoin Core: sem mempool próprio, sem confirmação independente do explorador.
- Sem coleta contínua nesta fase; o smoke observa a cadeia por alguns minutos.
