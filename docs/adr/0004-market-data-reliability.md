# ADR 0004 — Supervisão e recuperação de Market Data

**Data** 2026-11-30

**Estado** Aceito

## Problema

A conexão WebSocket agrega várias séries com disponibilidade independente.
A divergência entre o relógio da exchange e o relógio local torna ambígua a
latência calculada pela simples diferença de timestamps. A recuperação
precisa distinguir falha temporária, ausência de publicação e divergência
entre observações. O experimento inicial com SQLite 3.50.4 confirmou que
uma transação de leitura bloqueia o commit de um escritor em journal DELETE.

## Decisão

Sondar o relógio Spot em uma rotina independente e medir duração e envelhecimento
com relógio monotônico. Preservar os timestamps originais e expor a incerteza
da estimativa. Bloquear entregas temporalmente inconsistentes e preservar
as regras de reconciliação, os checkpoints e as lacunas existentes.

Usar status tipado em memória e consultas SQLite por identidade da série.
O SQLite v3 adiciona índices de finais e conflitos em uma migração transacional.
Usar WAL com FULL em SQLite 3.51.3 ou superior e nos ramos 3.50.7+ e 3.44.6+
que receberam o backport. Em runtimes sem a correção, usar rollback journal
DELETE com EXTRA. A espera por bloqueio permanece em até 5 s por conexão.
Usar arquivos locais em todos os modos.

## Alternativas consideradas

- Aplicar o offset aos timestamps persistidos. Isso perderia o registro original
  e introduziria a assimetria de rede nos dados atribuídos à exchange.
- Habilitar WAL em todas as versões. A versão embarcada do ambiente local está
  na faixa afetada por uma condição de corrida registrada pelo SQLite.
- Adotar banco ou telemetria externa. A carga medida usa o processo Python e
  o armazenamento transacional existentes.

## Consequências

O status distingue clock degradado, silêncio, backfill em curso, indisponibilidade
e parada. A disponibilidade efetiva pode ser observada após o commit no
processo atual. Leitores que mantêm transações abertas geram contenção no
modo DELETE. Em WAL o arquivo pode crescer enquanto leitores mantiverem
snapshots. O benchmark registra o modo usado e verifica integridade após a carga.
A validação com SQLite corrigido em WAL fica pendente neste ambiente.

Fontes oficiais consultadas em 2026-11-30.
[Binance Spot REST](https://developers.binance.com/en/docs/products/spot/rest-api)
· [SQLite WAL](https://sqlite.org/wal.html)
· [Durabilidade SQLite](https://sqlite.org/pragma.html#pragma_synchronous)
