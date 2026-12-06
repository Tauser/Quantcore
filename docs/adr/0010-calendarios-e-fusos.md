# ADR 0010 — Fusos IANA via tzdata e calendários oficiais de bolsa (F3.5)

Aceito em 2026-12-06 (America/Sao_Paulo) para a F3.5. Revisão exige novo ADR.

## Contexto

O prompt da 03.5 exige fuso IANA, horário de verão, feriados e fechamentos
antecipados de bolsas tradicionais só com fonte oficial qualificada, sem inventar
feriado ou horário. No Windows, `zoneinfo` não tem base de fusos do sistema e
depende do pacote `tzdata`; no Linux, usa a base do sistema operacional, que pode
ter outra versão. O AGENTS.md exige ADR para dependência ou fonte externa nova.

Fontes conferidas em 2026-12-05/06:

- **NYSE** — [Holidays & Trading Hours](https://www.nyse.com/trade/hours-calendars):
  sessão principal 9:30–16:00 ET, feriados 2026–2028 e fechamentos às 13:00 ET
  (2026-11-27, 2026-12-24, 2027-11-26, 2028-07-03, 2028-11-24).
- **JPX/TSE** — [Market Holidays](https://www.jpx.co.jp/english/corporate/about-jpx/calendar/)
  (atualizada em 2026-02-06), feriados 2026–2027, e
  [Trading Hours](https://www.jpx.co.jp/english/equities/trading/domestic/01.html)
  (atualizada em 2024-11-04): manhã 9:00–11:30 e tarde 12:30–15:30.
- **LSE** — a página [Business days](https://www.londonstockexchange.com/equities-trading/business-days)
  lista feriados a partir de dez/2026, mas não o horário de negociação, que fica
  num documento XLSX de parâmetros. A LSE também anunciou o LSE 24 para 2026.
- **Binance** — a documentação de klines declara `timeZone` padrão 0 (UTC); o
  adaptador Spot usa semana iniciando segunda-feira 00:00 UTC.

## Decisão

1. Adicionar `tzdata` (2026.6, IANA 2026f) como dependência de execução. Os fusos
   são carregados do pacote, não do sistema, para que Windows e Linux resolvam as
   mesmas regras. A versão IANA vai nos relatórios.
2. Registrar como `ExchangeCalendar` versionado apenas NYSE (`XNYS`, 2026–2028) e
   TSE (`XTKS`, 2026–2027), com URL, data de leitura, data declarada pela fonte e
   o texto original de cada data. Datas fora da cobertura geram `CoverageError`.
3. A LSE fica fora até haver horário oficial qualificado. A sessão "europe" é só
   uma convenção de pesquisa.
4. O conhecimento de um calendário (`known_at`) é a data de leitura da fonte, não a
   data que a página declara. Replays point-in-time anteriores a 2026-12-06 não
   veem calendário; estudos de 2026 com esses calendários são retrospectivos.
5. Sessões cripto "asia/europe/us" são convenções versionadas (`official=False`),
   separadas dos calendários de bolsa.
6. `scripts/verify_calendar_sources.py` confere cada data e frase de horário contra
   a página oficial. Ele roda fora da suíte, porque depende de rede, e guarda só
   status, hash e horário da leitura.

## Consequências

- Uma nova versão de calendário (novo ano ou revisão) entra como outra versão com
  `known_at` próprio, sem reescrever a anterior.
- A agenda econômica (FOMC, CPI etc.) e outras bolsas ficam para a F8.
- O uso das páginas é só para pesquisa local; as datas copiadas são fatos de
  calendário, mas nenhuma página é redistribuída.
