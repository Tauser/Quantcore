# ADR 0009 — OKX Spot como segunda venue de pesquisa (F3.4)

Aceito em 2026-12-06 (America/Sao_Paulo) para a F3.4. Revisão exige novo ADR.

## Contexto

O prompt da 03.4 exige pelo menos uma segunda fonte pública qualificada para
evidência cross-venue, ou o bloqueio dessa evidência. O registro de fontes lista
Bybit e OKX como candidatas. O AGENTS.md exige ADR para novo serviço externo.

Verificações de 2026-12-06:

- **Acesso.** Os endpoints públicos de mercado da OKX (`/api/v5/market/candles`,
  `/api/v5/market/history-candles`, `/api/v5/public/instruments`,
  `/api/v5/public/time`) respondem sem credenciais a partir do PC do projeto. O
  container cloud e a VM de pasta não alcançam `www.okx.com`.
- **Formato real conferido.** Cada vela vem como
  `[ts, o, h, l, c, vol, volCcy, volCcyQuote, confirm]`, da mais nova para a mais
  antiga, com `ts` de abertura em ms UTC. `confirm` vale `"0"` na vela em
  formação, inclusive em `history-candles`. BTC-USDT: `baseCcy=BTC`,
  `quoteCcy=USDT`, `state=live`, `tickSz=0.1`.
- **Limites.** Limite por IP nos endpoints públicos; código `50011` indica
  excesso. O adaptador espaça as requisições em 0,2 s, abaixo do menor limite
  publicado para histórico (20 requisições a cada 2 s). Páginas: 300 velas
  recentes, 100 no histórico.
- **Termos.** O [OKX API Agreement](https://www.okx.com/en-br/help/okx-api-agreement)
  (atualizado em 2026-07-28), seção 9.4, licencia Market Data para uso pessoal e
  não comercial e proíbe redistribuição e produtos de dados concorrentes,
  inclusive para endpoints públicos.
- **Alternativa.** Bybit V5 não foi qualificada nesta fase.

## Decisão

1. Qualificar **apenas** velas Spot da OKX (1m a 30m), em `quantcore.market_data.okx`,
   gravadas no mesmo `SQLiteCandleStore` como venue `okx` e símbolo canônico
   `BASE/QUOTE`.
2. Uma vela só é final se `confirm == "1"` e já fechou antes do recibo local.
3. O relógio UTC da OKX não é qualificado (`clock_qualified` falso). Toda evidência
   que use OKX é `research_only`, como USD-M (ADR 0008).
4. Os dados coletados ficam locais e não são publicados nem redistribuídos.
5. A comparação cross-venue aceita só venues em `QUALIFIED_VENUES` (`binance`, `okx`),
   ambas Spot, mesmo símbolo canônico, mesma quote, mesma cadência e mesmo corte.
   Qualquer outra venue recebe evidência `unavailable` explícita.

## Consequências

- Futuros, opções, trades e book da OKX continuam sem qualificação. Vencimentos
  (pendência da 03.3) seguem sem fonte.
- Binance Spot continua com a restrição da F1.6 para uso confirmatório.
- Uso comercial ou compartilhamento de resultados com dados brutos exige rever os
  termos e um novo ADR.
