# Arquitetura

## Fundação

O QuantCore adota um monólito modular Python 3.14 com pacote instalável em `src/quantcore` e testes em `tests`. O [ADR 0001](adr/0001-modular-foundation.md) documenta a adaptação da estrutura sugerida no prompt.

| Área | Responsabilidade |
| --- | --- |
| Domínio e contratos | Invariantes, modelos de dados imutáveis e formatos de intercâmbio. Dependências voltadas a tipos e regras. |
| Configuração | Leitura centralizada de variáveis de ambiente com a biblioteca padrão e validação com Pydantic. `QUANTCORE_LOG_LEVEL` tem valor padrão `INFO`. |
| API | A factory do FastAPI compõe dependências. O transporte expõe liveness em `GET /api/v1/health` e o esquema em `GET /api/v1/openapi.json`. |
| Processo | Uvicorn serve o aplicativo e a aplicação emite logs estruturados JSON com timestamps UTC. |

Os contratos e o domínio podem ser usados diretamente pelos testes ou pelos futuros motores. A API e os adaptadores consomem esses contratos e encapsulam detalhes HTTP, de rede ou de persistência.

A entrada do servidor é `quantcore.api:create_app`, com a opção `--factory` do Uvicorn. Liveness retorna HTTP 200 com `{"status":"ok"}` e verifica a resposta do processo. Os erros HTTP padronizados usam a estrutura `{"error":{"code":"…","message":"…"}}`. A prontidão para dependências será definida quando houver dependências operacionais.

## Evolução

1. Na Fase 1.1, o adaptador REST da Binance Spot recebe dados públicos e converte símbolos, preços, volumes e tempos no contrato OHLCV v1.
2. O comando local compõe cliente, ingestão e SQLite. A ingestão valida e grava cada página, registra procedência e relata cobertura e atualidade do recorte.
3. Motores consumirão observações disponíveis no instante de decisão e registrarão versões, entradas e evidências.
4. Backtesting e paper trading reutilizarão regras de estratégia e risco com políticas de execução simulada explícitas.
5. REST, WebSocket e eventos estruturados evoluirão com os casos de uso, conforme o [roadmap](roadmap/ROADMAP.md).

Novos módulos surgem com suas primeiras entregas. Serviços externos, filas e extrações de processo exigem requisito, evidência e ADR.

## Fluxo de inteligência planejado

1. Adaptadores públicos normalizam por fonte, instrumento e mercado. Ingestão e
   persistência preservam origem, revisões, qualidade e disponibilidade efetiva.
2. Motores especializados produzem evidências versionadas a partir dos contratos de
   domínio, com cobertura e incerteza explícitas.
3. O [Market Fusion Engine](MARKET_FUSION.md) combina essas evidências no mesmo
   corte temporal. Strategy e Risk consomem os resultados e aplicam suas próprias
   políticas. A API continua como fronteira de composição.
4. O Event Study Engine reutiliza a reprodução point-in-time para avaliar hipóteses
   offline. Um resultado de pesquisa só pode influenciar a fusão por meio de uma
   metodologia versionada e aprovada antes do período em que será utilizada.

O desenho mantém o monólito modular. O [ADR 0002](adr/0002-market-intelligence.md)
registra a fronteira entre observações, evidências, fusão e pesquisa.
