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

1. O adaptador de mercado recebe dados públicos e converte símbolos, preços, volumes e tempos em contratos normalizados.
2. A ingestão aplica regras de qualidade, registra procedência e persiste dados. O SQLite é a escolha inicial planejada para a Fase 1.
3. Motores consumirão observações disponíveis no instante de decisão e registrarão versões, entradas e evidências.
4. Backtesting e paper trading reutilizarão regras de estratégia e risco com políticas de execução simulada explícitas.
5. REST, WebSocket e eventos estruturados evoluirão com os casos de uso, conforme o [roadmap](ROADMAP.md).

Novos módulos surgem com suas primeiras entregas. Serviços externos, filas e extrações de processo exigem requisito, evidência e ADR.
