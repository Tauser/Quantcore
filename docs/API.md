# API local (F9.1)

FastAPI, somente leitura, **somente loopback**, em `/api/v1`. Não existe rota que crie, altere ou
envie ordens. Iniciar: `.\scripts\ops\start.ps1` (ou `python -m quantcore.api --port 8000`).

## Acesso

- Toda rota exige `Authorization: Bearer <QUANTCORE_API_TOKEN>` (token com 16+ caracteres, em `.env`,
  fora do Git). Sem token configurado nada é servido (503 `auth_not_configured`).
- Só pares e cabeçalho `Host` de loopback (bloqueia DNS rebinding); sem CORS; sem docs UI
  (`/openapi.json` em `/api/v1/openapi.json`, com token). Sem `proxy_headers`.
- Limite de taxa por processo (20/s, rajada 60), limite de página 500, erros no formato
  `{"error": {"code", "message"}}` sem eco da entrada.

## Configuração (`QUANTCORE_API_*`)

`TOKEN`, `DATA_DIR` (padrão `data`: macro, notícias, on-chain), `CANDLES_DB`, `PAPER_DIR`, `REGISTRY`,
`LOG_DIR` (rotação 5 MB × 5), `RATE_PER_SECOND`, `BURST`, `MAX_STREAMS`.

## Rotas (GET)

| Rota | Conteúdo |
| --- | --- |
| `/health`, `/ready`, `/catalog` | liveness, disponibilidade por dataset, catálogo |
| `/candles/{venue}/{market}/{BASE-QUOTE}/{tf}`, `/quality/candles/...` | candles finais paginados por cursor; `as_of` filtra pelo fim do candle |
| `/macro/{dataset}` | leitura point-in-time por vintage |
| `/onchain/blocks`, `/onchain/metrics` | cadeia observada e métricas (hashrate é estimativa) |
| `/news` | títulos, links e trechos dentro do limite de cada fonte |
| `/strategies`, `/risk/policy`, `/experiments` | catálogo, política simulada, registry |
| `/paper/accounts`, `/paper/accounts/{a}`, `.../events` | contas simuladas e journal paginado |
| `/events/paper/{a}` | SSE do journal (abaixo) |
| `/context/{asset}`, `/reports/context/{asset}` | leitura contextual e relatório validado (hoje só BTC) |
| `/metrics` | métricas do processo, alertas (disco, contas paper que pedem atenção) |
| `/trades`, `/book`, `/derivatives` | `503 dataset_unavailable`: não há dataset persistido/licenciado |

## Painel

`GET /` e `/assets/*` entregam os arquivos compilados de `web/dist` (`QUANTCORE_API_WEB_DIR`). São os
únicos caminhos sem token, porque o navegador não o envia ao abrir a página; não contêm dados. A
verificação de loopback vale para eles também.

## Mercado ao vivo (F10.1)

Binance Spot pública, lida sob demanda e mantida só em memória ([ADR 0012](adr/0012-painel-web-e-mercado-ao-vivo.md)).
Não é registro point-in-time. Símbolo é `BASE-QUOTE`; valores são texto.

| Rota (GET) | Conteúdo |
| --- | --- |
| `/market/symbols?quote=&search=&limit=` | pares Spot em negociação (catálogo em memória por 1 h) |
| `/market/candles/{symbol}/{intervalo}?limit=&before=` | até 1000 velas, com a vela em formação (`final=false`) |
| `/market/tickers?symbols=A-B,C-D` | variação de 24 h de até 20 pares (cache de 2 s) |
| `/market/depth/{symbol}?limit=5..100` | livro de ofertas visível agora |
| `/market/trades/{symbol}?limit=` | até 500 negócios recentes |
| `/market/indicators` | catálogo dos indicadores para a tela (fórmula, parâmetros, sobreposto ou painel) |
| `/market/indicators/{symbol}/{intervalo}/{nome}?p=chave:valor&limit=` | valores do motor da F2 sobre as velas finais (padrão 700, até 1000) |
| `/market/screener?quote=&sort=gainers|losers|volume&min_volume=&limit=` | variação de 24 h de todos os pares (cache de 60 s) |
| `/market/derivatives/{symbol}` | marcação, índice, funding, open interest e long/short do perpétuo USD-M (cache de 10 s; só observação, ADR 0008) |
| `/events/flow/{symbol}` | SSE: `book` (20 níveis, 1 por segundo), `trade` (negócios agregados) e `status` |
| `/events/liquidations/{symbol}` | SSE: `liquidation` publicadas pela corretora (parciais) e `status` |
| `/market/regimes/{symbol}` | classificadores da F3 em 15m, 1h, 4h e 1d (descritivo; não é sinal) |
| `/calendar` | status e próximas sessões de NYSE e TSE e sessões cripto convencionadas |
| `/events/market/{symbol}/{intervalo}` | SSE: `candle`, `status` (conectado ou não) e heartbeat |

Os indicadores usam o mesmo motor versionado da pesquisa, mas sobre velas lidas na hora: servem à
tela e não são evidência point-in-time. A volatilidade anualizada usa 365 dias (mercado 24/7). A
`anchored_vwap` fica de fora porque a tela ainda não escolhe a âncora. O Ichimoku aparece sem
deslocamento das linhas. O painel guarda no navegador só preferências, desenhos e alertas de preço do usuário; os alertas só são
verificados com o painel aberto.

Erros da fonte: 502 `upstream_unavailable`/`upstream_invalid`, 503 `upstream_throttled`. Os streams
contam no mesmo teto `MAX_STREAMS`.

## SSE

`GET /api/v1/events/paper/{conta}?cursor=N&follow=true`. O primeiro evento é `snapshot`; o `id` é a
sequência do journal da conta, então reconectar com `Last-Event-ID` (ou `cursor`) entrega exatamente o
que faltou, sem buffer que estoure. Journal menor que o cursor (conta substituída) gera `reset`. Há
heartbeat, limite de streams simultâneos e a leitura é por demanda (cliente lento só se atrasa).

## Exemplo

```powershell
Invoke-RestMethod http://127.0.0.1:8000/api/v1/ready -Headers @{ Authorization = "Bearer $env:QUANTCORE_API_TOKEN" }
```
