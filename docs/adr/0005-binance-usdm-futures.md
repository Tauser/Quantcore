# ADR 0005 — Coleta pública de perpétuos USD‑M

**Data** 2026-11-30

**Estado** Aceito

## Problema

Spot e USD‑M compartilham parte da infraestrutura Binance. Os instrumentos
USD‑M têm moeda de margem, volumes próprios, métricas por população e
liquidações cuja cobertura depende do feed. Uma observação recebida quando o
relógio está degradado precisa continuar auditável sem entrar na leitura causal.

## Decisão

Usar contratos de domínio versionados e separados de OHLCV Spot. Reutilizar
transporte HTTP, cooldown, supervisão de relógio, opções de fila e escrita SQLite
em worker. Aplicar limites REST específicos do USD‑M e canais combinados no
roteamento `/market`. Identificar o instrumento pelo catálogo e preservar o
tipo de contrato informado pela fonte.

Versionar o namespace de derivativos com `futures_schema` e tabelas separadas
para séries e liquidações. A migração roda na mesma base transacional que o
Spot e mantém `PRAGMA user_version=3`. Reter observações com chaves de
deduplicação independentes da hora de recepção. Preservar divergências e filtrar
a confirmação por disponibilidade e conflito observáveis no instante consultado.

## Alternativas consideradas

- Estender OHLCV Spot, o que exigiria atribuir semântica de derivativos a campos
  já consumidos por clientes Spot.
- Usar um SQLite independente, o que exigiria configurar e operar dois arquivos.
- Usar timestamps corrigidos por offset, o que descartaria o valor original
  registrado pelo coletor e introduziria dependência da estimativa de rede.

## Consequências

As duas coletas podem operar sobre o mesmo arquivo. A profundidade histórica
varia por endpoint. A reconexão retoma os streams e o operador pode recuperar
candles finais pela CLI histórica. Mark, index, funding anunciado e liquidações
observadas durante interrupções dependem da cobertura efetivamente recebida.

Fontes oficiais consultadas em 2026-11-30.
[Binance USD‑M REST](https://developers.binance.com/en/docs/catalog/core-trading-derivatives-trading-usd-s-m-futures/api/rest-api/market-data)
· [Roteamento USD‑M](https://developers.binance.com/en/docs/products/derivatives-trading-usds-futures/websocket-market-streams/Important-WebSocket-Change-Notice)
