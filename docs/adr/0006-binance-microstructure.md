# ADR 0006 — Trades públicos, book local e disponibilidade após commit

Data 2026-11-30 · Aceito para a Fase 1.5

## Problema

Trades individuais, agregados e deltas têm frequências, identificadores e
coberturas diferentes. O livro depende do encadeamento entre snapshot e
eventos. A hora de processamento local precede o commit e pode divergir
do relógio da exchange.

## Decisão

- Usar séries independentes por mercado, instrumento e tipo. Conservar os
  IDs publicados, o lado maker e a procedência. Registrar lacunas de IDs
  em transação com os trades e tentar preencher intervalos por REST com
  paginação inclusiva quando o endpoint público oferece `fromId`.
- Manter estado do book por símbolo com fila limitada e uma geração a cada
  sincronização. Guardar o snapshot, os deltas aplicados e o melhor preço
  observado. A janela de preços cobertos é limitada pelo snapshot. Se ela
  esgotar, o book entra em ressincronização. Agendar novo snapshot por
  rotação de geração e recomeçar em caso de perda da sequência.
- Reusar SQLite v3, com tabelas e índices aditivos, escritas em lote e
  concorrência de escrita serializada por coletor. Manter timestamps brutos
  e gravar o recibo de disponibilidade após a transação dos dados. Uma
  interrupção entre as duas gravações deixa a observação sem evidência
  causal. Consultas de auditoria incluem esses registros.
- Particionar o polling USD‑M por símbolo e recurso, usando cotas já
  compartilhadas pelo cliente HTTP. Os candles finais têm checkpoint
  independente e usam o mecanismo de cobertura e lacunas do Spot.
- Manter retenção sem descarte automático. Medir tamanho, taxas e pressão
  das filas. Deixar logs operacionais a cargo do supervisor do processo.

## Alternativas

Um único protocolo de book simplificaria a implementação, porém perderia a
checagem do predecessor USD‑M. Uma base temporal dedicada acrescentaria
implantação e operação sem medições de longa duração no SQLite. Uma
marca de disponibilidade criada antes do commit permitiria consulta
histórica a um horário em que o dado ainda estava em trânsito.

## Consequências

A disponibilidade pode ficar conservadora durante degradação de relógio
ou recuperação do processo. Snapshots agendados criam uma curta transição
em que o book está inicializando. A reexecução usa IDs e checkpoints
persistidos. A capacidade de reproduzir um book é limitada pela geração,
pelos preços cobertos e pelo escopo público da fonte. A retenção e a
estabilidade prolongada dependem de medições adicionais.

Referências oficiais da Binance consultadas em 2026-11-30.
[Spot REST](https://developers.binance.com/docs/binance-spot-api-docs/rest-api/market-data-endpoints) ·
[Spot WebSocket](https://github.com/binance/binance-spot-api-docs/blob/master/web-socket-streams.md#how-to-manage-a-local-order-book-correctly) ·
[USD‑M REST](https://developers.binance.com/en/docs/catalog/core-trading-derivatives-trading-usd-s-m-futures/api/rest-api/market-data) ·
[Rotas WebSocket USD‑M](https://developers.binance.com/en/docs/products/derivatives-trading-usds-futures/websocket-market-streams/Connect) ·
[Sincronização de book USD‑M](https://developers.binance.com/en/docs/products/derivatives-trading-usds-futures/websocket-market-streams/How-to-manage-a-local-order-book-correctly)
