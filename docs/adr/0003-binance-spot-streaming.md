# ADR 0003 — Assinatura contínua e recuperação de candles Binance Spot

**Data** 2026-11-30

**Estado** Aceito

## Problema

O REST retorna snapshots paginados de klines com fechamento inferido. O
WebSocket envia atualizações com timestamp da exchange e confirmação explícita
de fechamento. Ambos entregam observações da mesma janela e podem divergir.
Começar pelo histórico abre um intervalo entre o corte REST e a assinatura.

## Decisão

Assinar primeiro em uma conexão combinada. Processar eventos com buffer
limitado enquanto se consulta o histórico por páginas. Em caso de saturação
persistente, reconectar e reparar finais. Usar o protocolo Spot com um comando
de assinatura por conexão e resposta automática ao ping via `websockets`.
Pacear tentativas de conexão e requisições REST dentro do processo.

Manter chave lógica e observação corrente no SQLite. Adicionar OHLCV v2 com
horários observados, watermark WebSocket por candle, auditoria de conflitos e
progresso durável de recuperação por série. O checkpoint avança na mesma
transação que registra as lacunas ainda abertas. A reconciliação dá precedência
ao fechamento explícito quando o evento está em ordem para aquela chave.
[Contrato](../DATA_CONTRACTS.md#ohlcv-v2--streaming-binance-spot)

## Alternativas consideradas

- Fazer toda a carga REST antes da assinatura. Deixaria o corte inicial sem uma
  sobreposição confiável entre as fontes.
- Manter todas as revisões de cada parcial. Atenderia a replays intrabar e
  ampliaria o armazenamento além do necessário para a entrega.
- Usar fila ou serviço externo. Adicionaria dependências operacionais a um
  fluxo executado dentro do monólito.

## Consequências

O SQLite preserva a versão corrente e as divergências registradas. Revisões
parciais substituídas e parciais perdidas em desconexões podem faltar em um
replay. A espera antes de usar REST reduz o risco de publicação atrasada.
Cada processo aplica seu orçamento local. A cota do IP é compartilhada na
Binance e depende também de outros processos que usem esse IP.

Documentação oficial consultada em 2026-11-30.
[Protocolo WebSocket Spot](https://github.com/binance/binance-spot-api-docs/blob/master/web-socket-streams.md)
· [Klines REST](https://developers.binance.com/en/docs/catalog/core-trading-spot-trading/api/rest-api/market#klinecandlestick-data)
· [Limites REST](https://developers.binance.com/en/docs/products/spot/rest-api)
