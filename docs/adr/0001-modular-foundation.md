# ADR 0001 — Fundação modular

**Data** 2026-11-29

**Estado** Aceito para a Fase 0

## Problema

A fundação deve definir limites de domínio e transporte, garantir contratos verificáveis e permitir adicionar os motores em ordem de dependência. O [prompt de origem](../INITIAL_PROMPT.md) propõe vários diretórios e uma lista de tecnologias para avaliação.

## Decisão

Adotar um monólito modular com Python 3.14 e um pacote instalável em `src/quantcore`. A fundação inclui contratos imutáveis e esquema com Pydantic 2, FastAPI e Uvicorn para liveness e OpenAPI JSON, configuração por variáveis de ambiente com a biblioteca padrão e logs da aplicação em JSON com UTC. A factory da API é a fronteira de composição. O domínio e os contratos têm uso independente da API, rede e persistência.

Integrar Ruff, mypy, pytest, Hypothesis e pip check na validação de desenvolvimento. Registrar versões exatas em `requirements-dev.lock` para o ambiente Python 3.14 em Windows. O esquema fundamental usa UTC e representação decimal exata.

## Alternativas consideradas

- Distribuir motores entre `apps/` e `packages/`. A estrutura proposta no prompt tem equivalência modular dentro de `src/quantcore`, com um ponto de instalação e fronteiras verificáveis. Separar distribuições pode ser útil com ciclos de publicação ou execução independentes.
- Adicionar bancos, filas ou serviços para todos os motores. O SQLite fica planejado para a Fase 1, quando a ingestão estabelecer requisitos de persistência.
- Adotar CCXT, WebSocket, NumPy, bibliotecas de indicadores, otimização e ML já na fundação. A seleção fica vinculada a requisitos de integração e referências matemáticas das fases correspondentes. PostgreSQL, DuckDB, Parquet, Redis e infraestrutura de implantação também ficam vinculados a requisitos futuros.

## Consequências

Os primeiros incrementos compartilham empacotamento e processo. Novos módulos surgem com a entrega que os utiliza, evitando diretórios e módulos vazios. Distribuição de processos, portabilidade e escolhas de armazenamento, ciência de dados e observabilidade demandam evidência própria quando entrarem no escopo.
