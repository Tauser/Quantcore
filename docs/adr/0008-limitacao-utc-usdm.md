# ADR 0008 — Limitação aceita de visibilidade UTC dos dados USD-M

Aceito em 2026-12-05 (America/Sao_Paulo) pelo Product Owner.

## Contexto

A auditoria da F2.5 reproduziu uma corrida no `SQLiteFuturesStore`: o relógio
do certificado é lido após o commit dos dados e antes da transação que publica
o certificado. O timestamp preservado não prova, sozinho, que um leitor já via
o dado naquele corte. [Achado](../reviews/phase2.5-feature-engine.md#achado-causal-em-revisão)

O relógio local não oferece limite absoluto UTC autenticado: em 2026-12-05,
`w32tm` informou dispersão de raiz de 7,78 s, e os smokes estimaram incerteza
próxima de 300 ms contra o horário público da Binance. A alternativa
prospectiva com carimbos [RFC 3161](https://www.rfc-editor.org/rfc/rfc3161.html)
exigiria uma autoridade externa (serviço e dependência novos, ADR 0007), seria
aplicável apenas a capturas novas e teria janela útil vazia sob a precisão
típica de autoridades públicas (ordem de 1 s) frente a barreiras de escrita
de cerca de 12 ms, a menos que a ingestão fosse bloqueada por segundos a cada
captura.

Nenhum mecanismo posterior qualifica retroativamente o que já foi coletado.

## Decisão

1. A ausência de prova UTC de visibilidade histórica dos dados USD-M é uma
   **limitação aceita** e não bloqueia o gate integrado da Fase 2.
2. O bloqueio em código permanece: `confirmable_as_of` e `purpose="confirmatory"`
   levantam `FuturesUTCVisibilityError`. Leituras USD-M só são possíveis por
   `research_as_of`, `purpose="research"` ou `--research-only`, e todos os
   resultados derivados (incluindo bundles, recibos e `WitnessedDerivative`)
   permanecem `research_only`.
3. As evidências históricas da F2.4 e da F2.5 baseadas em certificados USD-M
   são válidas como replays do estado persistido, sem alegação de que um
   leitor as observou no corte registrado.
4. A prova UTC por autoridade de carimbo de tempo (rascunhos
   `utc_timestamp.py` e `utc_window.py`) fica como item opcional do backlog,
   não integrado e fora do gate. Reabrir exige nova decisão, avaliação da
   autoridade e medida de impacto na ingestão.

## Consequências

- Consumidores das fases 3 a 5 que precisem de disponibilidade causal
  confirmatória de USD-M devem tratá-la como indisponível, abster-se ou usar
  a modalidade de pesquisa declarada. Backtests sobre USD-M precisam declarar
  a premissa de disponibilidade usada (por exemplo, atraso conservador sobre
  o horário de evento da exchange) e não podem alegar PIT local comprovado.
- Candles Spot seguem sob a restrição da F1.6, independente deste ADR.
- Nenhuma alteração de código é necessária: a decisão formaliza o bloqueio
  já implementado em `503dccd`.

## Alternativas consideradas

- **Concluir a prova RFC 3161 antes de fechar a F2.** Rejeitada agora: custo
  de várias sessões, dependência externa, benefício restrito a dados novos e
  janela provavelmente vazia sob a precisão disponível.
- **Liberar leituras confirmatórias com margem fixa.** Rejeitada: a margem não
  é autenticada e mascararia a corrida de publicação.
