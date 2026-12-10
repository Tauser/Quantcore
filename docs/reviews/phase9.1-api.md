# Checkpoint 09.1 — API e eventos

Estado: `implemented` (sem commit). Referência: [API.md](../API.md).

API somente leitura em `quantcore.api`, loopback e token obrigatório, paginação, as-of, erros tipados,
Decimal como texto, SSE do journal paper com retomada sem perda. Sem rota de ordem. Evidências: testes
de contrato (OpenAPI só com GET), acesso negado, causalidade (candles e macro), catálogo/ausência,
stream (sem buraco, retomada, reset, limite), teste integrado ingestão → API; smoke real com uvicorn.
Limites: trades, book e derivativos não são servidos (não há dataset persistido); `/context` só BTC;
jobs locais não foram necessários.
