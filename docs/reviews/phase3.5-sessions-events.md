# F3.5 — Sessões e eventos de mercado: checkpoint, revisão e smoke

Incremento na `main`, a partir de `2fb92b3`. Prompt:
[03.5-sessions-events.md](../roadmap/prompts/03.5-sessions-events.md).
Estado: ver [Decisão](#decisão). Este documento não é o gate integrado da Fase 3.

## Escopo entregue

- **Fusos e convenções** (`intelligence/session_calendar.py`): fusos IANA lidos do
  pacote `tzdata` (2026.6, IANA 2026f; [ADR 0010](../adr/0010-calendarios-e-fusos.md)),
  conversão de hora local com rejeição de horário inexistente ou ambíguo de DST,
  convenções de sessão versionadas e sempre `official=False`:
  - `utc-blocks/v1`: os blocos UTC da F3.4 (`session_of`), testados como equivalentes;
  - `local-business-hours/v1`: Tóquio 9–17, Londres 8–17 e Nova York 8–17, hora local,
    todos os dias, seguindo o DST de cada fuso.
  Segmentação por rótulo constante (`europe+us` é sobreposição, `off` fica fora de
  toda janela) e fronteiras cripto UTC de dia, semana (segunda 00:00) e mês.
- **Calendários oficiais** (`intelligence/market_calendar.py`,
  `market_calendars_data.py`): `ExchangeCalendar` versionado com fontes (URL, leitura,
  data declarada), cobertura explícita, feriados e fechamentos antecipados com o
  texto original. Fora da cobertura: `CoverageError` ou status `uncovered`.
  - NYSE (`XNYS`) 2026–2028: 9:30–16:00 ET, 29 feriados, 5 fechamentos às 13:00.
  - TSE (`XTKS`) 2026–2027: manhã 9:00–11:30 e tarde 12:30–15:30, 41 datas de feriado.
  - LSE fora: a página oficial não publica o horário de pregão.
- **Versões e disponibilidade**: `CalendarRegistry.at` devolve só a versão conhecida
  no corte (`known_at` = leitura da fonte), `latest` serve estudos retrospectivos e
  `revision` lista feriados adicionados ou removidos e mudança de horário.
- **Eventos**: `ScheduledEvent` (previsto, com `known_at`), `EventObservation`
  (ocorrido, cancelado ou movido, com `observed_at`) e `view_event`, que separa
  `not_known`, `scheduled`, `due_unconfirmed`, `occurred`, `cancelled` e `moved`.
  `current_events` usa a versão vigente no corte. Uma revisão que fecha um dia
  remove os eventos desse dia. `overlapping_events` marca janelas que se cruzam.
- **Métricas descritivas** (`intelligence/session_metrics.py`): `window_stats`
  (retorno, variância realizada, amplitude e volume por janela half-open),
  `summarize_by_label` (taxas por hora, para comparar janelas de tamanhos
  diferentes), `seasonality` (por hora, dia da semana ou sessão), `event_windows`
  (pré e pós-evento, com sobreposições) e a evidência `session/session-activity/v1`.
  Esta última compara o volume por hora da última sessão completa com a mediana
  das 10 anteriores de mesmo nome: `elevated` a partir de 2x, `subdued` até 0,5x,
  `typical` entre os dois. A variância contrária entra como contradição.

## Regras de abstenção

- Janela ainda aberta no corte ou com vela existente mas não disponível:
  `insufficient`. Vela ausente: `gap`. Fronteira fora da grade (por exemplo,
  14:30 com velas de 1h): `domain`, sem deslocar a janela.
- Velas fora de ordem, duplicadas ou desalinhadas são erro do chamador.
- `session-activity` abstém com menos de 11 sessões completas (`warm_up`), qualquer
  janela incompleta (`insufficient`) e linha de base sem volume ou variância (`domain`).
- Nenhuma métrica é previsão. As razões são descritivas e relativas a uma amostra
  declarada.

## Testes

25 testes sintéticos em `tests/test_intelligence_sessions.py`. Cobrem:

- DST: gap e fold em Nova York, e as quatro combinações de horário de verão
  EUA/Reino Unido, inclusive março e fim de outubro, quando a sobreposição
  europe+us passa a ter 5 h.
- Equivalência com a `session_of` da F3.4.
- Fronteiras cripto: virada do ano, ano bissexto e entrada com fuso.
- Calendário: dia da semana do texto original contra a data, NYSE em EDT e EST,
  Thanksgiving, early close, fim de semana e falta de cobertura, além do intervalo
  de almoço da TSE.
- Validações contra datas inventadas ou inconsistentes.
- Revisão publicada depois: invisível antes do `known_at` e, depois, substitui a
  versão anterior.
- Eventos previstos, ocorridos, cancelados e movidos, e eventos sobrepostos.
- Janela incompleta, vela atrasada, velas desordenadas e evento fora da grade.
- `session-activity` com replay determinístico.
- Fusos com caixa diferente ou separador do Windows.

O gate no Windows passou em 2026-12-06 (Python 3.14.4): Ruff check e format,
mypy sem erros em 108 arquivos, 916 testes (876 rastreados mais 40 `utc_*` não
rastreados) e pip check.

## Revisão independente

Um agente revisor separado (sem editar código) rodou os testes e conferiu cada
data contra o dia da semana do texto da fonte. Não houve bloqueante. Dos dez
achados não bloqueantes, nove foram corrigidos:

1. `window_stats` aceitava velas duplicadas ou fora de ordem: agora levanta erro.
2. Versões de um calendário eram contadas em dobro: `current_events` usa a versão
   vigente e `latest_versions` deduplica por id.
3. Um evento fora da grade derrubava `event_windows`: agora abstém como `domain`.
4. Vela atrasada era rotulada `gap`: agora é `insufficient`.
5. `SessionWindow` aceitava hora em gap ou fold de DST: as transições de
   2000 a 2040 são validadas no construtor.
6. A busca de fuso divergia entre Windows e Linux: a chave precisa constar
   exatamente na lista do `tzdata`.
7. Smoke: o placebo foi rotulado como retrospectivo, a disponibilidade suposta
   está no JSON e há validação de fuso e duração.
8. Um teste tautológico foi reescrito e entraram testes de sobreposição positiva,
   `moved`, revisão que cancela evento e ordem das velas.
9. `revision` passou a sinalizar mudança de fases, fuso ou cobertura.

Aberto: o verificador de fontes acha cada texto em qualquer lugar da página, não
na coluna do ano, e não detecta feriado que a página tenha e o calendário omita.
O teste de dia da semana reduz o risco, mas não o elimina.

## Smoke

Execução no PC em 2026-12-06 (`scripts/smoke_sessions.py`), em
`.artifacts/phase3.5/` (local, não versionado). Os dados são de pesquisa
(`research_only`).

- **Fontes**: `verify_calendar_sources.py` com status 200 nas três páginas, 36 + 41 + 2
  frases conferidas e nenhuma ausente (`calendar-sources.json` guarda os sha256).
  Leitura às 04:27 UTC; `RETRIEVED_AT` = 04:28 UTC.
- **Dados**: backfill Binance Spot de 2026-10-05 a 2026-12-05, sem lacunas. São
  17.568 velas de 5m em BTC/USDT e ETH/USDT, 61 de 1d e 8 semanas finais de 1w.
- **Fronteiras cripto reais**: todas as velas 1d abrem às 00:00 UTC e todas as 1w na
  segunda-feira às 00:00 UTC, sem divergência. A virada de mês não foi conferida
  com dados reais, porque o adaptador Spot não aceita `1M`.
- **DST na amostra**: a sessão europe abre às 07:00 UTC em 20 dias e às 08:00 UTC em
  41, com a troca em 25/10. A sessão us abre às 12:00 UTC em 27 dias e às 13:00 UTC
  em 34, com a troca em 01/11.
- **Sessões** (`local-business-hours/v1`, volume por hora, 61 janelas, nenhuma
  abstenção): a sobreposição europe+us é a maior nas duas séries. Em BTC, 1265
  contra 787 a 876 nas demais; em ETH, 19.823 contra 11.566 a 14.169.
- **Sazonalidade por hora UTC**: o maior volume médio fica entre 13h e 16h UTC.
  BTC: 15h, 14h e 13h. ETH: 15h, 14h e 16h.
- **Eventos de bolsa (retrospectivo, ±30 min)**: 256 eventos e nenhum par sobreposto.
  Das janelas, 255 ficaram válidas e uma deu `gap`. Mediana pós/pré:
  - abertura NYSE: variância 4,25 (BTC) e 4,66 (ETH), volume 2,18 e 2,19;
  - fechamento NYSE: cerca de 0,8 a 0,9;
  - abertura da manhã TSE: variância 1,78 (BTC) e 1,57 (ETH), volume 1,39 e 1,19;
  - demais fases TSE: 0,71 a 1,05.
- **Placebo**: no Thanksgiving (26/11, NYSE fechada), no mesmo horário da abertura
  (14:30 UTC), a razão de volume foi 1,78 (BTC) e 1,55 (ETH). Parte do efeito da
  abertura aparece sem pregão, então não se pode atribuí-lo só à NYSE. A causa não
  foi investigada; a agenda econômica fica para a F8.
- **Point-in-time**: zero dos 256 eventos estavam conhecidos na data em que
  ocorreram, porque os calendários foram lidos em dezembro. Todo estudo de evento
  desta amostra é retrospectivo.
- **session-activity** (walk-forward, 47 cortes por sessão, disponibilidade suposta
  no fechamento + 2 s): BTC asia 7 `elevated`, 3 `subdued` e 37 `typical`; europe
  4/6/37; us 6/7/34. ETH asia 10/4/33; europe 5/6/36; us 7/7/33. Entre 5 e 11 cortes
  por sessão tiveram contradição com a variância. O replay é idêntico.
- **Relógio do PC**: `w32tm /query /status` mostrou "Local CMOS Clock", sem
  sincronização. Isso não afeta as velas REST, mas o `retrieved_at` das fontes
  depende desse relógio. O arredondamento de 1 minuto cobre só desvios pequenos.

## Limitações

- Só há calendários de NYSE (2026–2028) e TSE (2026–2027). Faltam LSE, CME e outras
  bolsas, assim como agenda econômica (F8) e calendários anteriores a 2026.
- `known_at` é a data de leitura. Replays point-in-time antes de 2026-12-06 não veem
  calendário. Ainda não há trilha de publicação histórica das fontes.
- A ocorrência de eventos não é coletada de fonte oficial: `EventObservation` existe
  como contrato, mas o smoke não grava observações.
- As convenções de sessão são escolhas de pesquisa, não horários oficiais.
- A amostra tem 60 dias, dois ativos e uma venue. Os números são descritivos.

## Decisão

F3.5 `verified` com escopo explícito: calendários oficiais de NYSE e TSE com origem,
versões e fronteiras verificadas; convenções cripto separadas do horário de bolsa;
DST, revisões, disponibilidade e janelas incompletas testados; smoke real. Há
pendências não bloqueantes:

- LSE e outras bolsas sem fonte de horário;
- verificador de fontes sem checagem de coluna e de completude;
- virada de mês sem conferência com dados reais;
- relógio do PC sem NTP.
