# Status do projeto

Atualizado em 2026-11-30 (America/Sao_Paulo).

Pós-Fase 0: auditoria externa aprovada com ressalvas, conforme informado pelo usuário.
Harness otimizado pelo coordenador, sem subagentes: Sol/medium, dois filhos simultâneos
no máximo e profundidade um. Os 19 perfis foram preservados. Estado compacto e
validação da entrega mais recente: [SESSION_HANDOFF.md](../SESSION_HANDOFF.md).

Fase 0 implementada e validada localmente com as limitações operacionais abaixo.
Fases 1.1 e 1.2 implementadas e validadas com Binance Spot público. Os próximos
incrementos da Fase 1 e as fases 2–9 estão planejados.

## Entregas

- Python 3.14.4 em ambiente virtual local, dependências exatas registradas no lock.
- Pacote src/quantcore, contratos OHLCV imutáveis, UTC e Decimal exato.
- Configuração via ambiente, logs JSON, API liveness/OpenAPI sem GUI.
- Requisitos, arquitetura, ADR, backlog e documentação por motor.
- 19 perfis de agentes, oito skills locais e colaboração nativa real.
- Scripts de instalação, qualidade e smoke HTTP em loopback.

## Validação concluída

Gate integrado: 80 testes aprovados; Ruff lint/formatação, mypy e pip check sem erros.
Smoke HTTP real: health 200 e OpenAPI 200, servidor encerrado ao terminar.
Revisão independente Astra: 80 testes aprovados em execução separada, sem bloqueadores
restantes após correções. As oito skills passaram no validador skill-creator.
Veja [evidências](VALIDATION.md) e [revisão](reviews/phase0.md).

## Limites e próximas tarefas

Indicadores, sinais, backtesting, paper trading, notícias e ML seguem planejados.
Linux e ARM64 ainda não foram validados. A API local opera em loopback sem autenticação.

A configuração geral foi confirmada pelo app-server. O autocarregamento individual
dos TOML na sessão atual não é observável pela ferramenta de colaboração; os agentes
foram executados explicitamente com modelos e instruções solicitados. Uma nova sessão
deve confirmar reconhecimento dos perfis. Não houve substituição silenciosa de modelo.

Os incrementos seguintes aguardam autorização. [Backlog](BACKLOG.md)

## Expansão do planejamento de inteligência de mercado

- Os dez motores planejados estão rastreados pelos requisitos MI-01 a MI-10,
  pelos critérios de aceite do backlog e pela sequência do roadmap. A primeira
  fusão está planejada para F3, os primeiros estudos para F5 e a expansão de
  contexto macro, on-chain e notícias para F8.
- Atualizados MASTER_PLAN, ARCHITECTURE, REQUIREMENTS, DATA_CONTRACTS, ROADMAP,
  BACKLOG e AGENT_REGISTRY. Criados o [registro de fontes](DATA_SOURCE_REGISTRY.md),
  as [hipóteses de pesquisa](RESEARCH_HYPOTHESES.md), a [especificação de fusão](MARKET_FUSION.md)
  e o [ADR 0002](adr/0002-market-intelligence.md).
- Validação desta entrega com `.\.venv\Scripts\python.exe scripts/check.py` no
  Python 3.14.4. Passaram os 80 testes, Ruff lint e formatação, mypy, pip check e
  o validador de 19 perfis e oito referências de skills.
- A triagem de fontes foi documental. Custos, licenças, latência e cobertura
  histórica ainda precisam de verificação por dataset e endpoint. Motores e
  contratos futuros permanecem no planejamento.

## Fase 1.1 — Market Data Foundation

- Entrega em `src/quantcore/market_data` com CLI, adaptador REST assíncrono,
  ingestão paginada e SQLite v1. A configuração e os logs JSON reutilizam a
  infraestrutura da Fase 0. O HTTPX já fixado no lock passou a dependência
  de execução. O contrato OHLCV v1 e os perfis do harness foram preservados.
- A coleta resolve `BASE/QUOTE` via `exchangeInfo`, consulta o relógio da
  Binance em `/api/v3/time` e obtém candles em `/api/v3/klines`. Documentação
  oficial consultada em 2026-11-30. [Endpoints públicos](https://developers.binance.com/en/docs/products/spot/faqs/market_data_only) · [Campos de kline](https://developers.binance.com/en/docs/catalog/core-trading-spot-trading/api/rest-api/market#klinecandlestick-data) · [Limites REST](https://developers.binance.com/en/docs/products/spot/rest-api)
- Gate `.\.venv\Scripts\python.exe scripts/check.py` no Python 3.14.4.
  **120 testes passaram**, com Ruff lint/formatação, mypy, pip check e
  validação dos 19 perfis e oito referências de skills. A suíte usa fixtures
  identificadas e roda sem rede. O smoke da Fase 0 confirmou health e OpenAPI HTTP 200.
- Smoke online `.\.venv\Scripts\python.exe scripts/smoke_binance.py` em
  2026-11-30. Consultou **1.381 símbolos negociáveis** e coletou **5 candles finais**
  de BTC/USDT 1m no recorte de 2024-01-01, das 00:00 às 00:05 UTC, em três páginas.
  Gravou e reabriu o SQLite temporário. A segunda coleta manteve cinco registros
  idênticos, com zero novas linhas, zero atualizações e zero lacunas. A execução
  direta do comando `backfill` também gravou os cinco candles no mesmo recorte.
- Limites verificados. A resposta REST traz horário de fechamento, com
  `is_final` inferido pelo corte temporal, e pode ter atraso de publicação.
  No smoke, a Binance retornou horário cerca de dez segundos à frente do local.
  A coleta usa o menor relógio como corte e expõe ambos no relatório. Os candles
  de calendário mensal, as cotas distribuídas por IP e o armazenamento de
  versões históricas ficam fora deste incremento. O banco do smoke é temporário.
  [Contratos](DATA_CONTRACTS.md) · [Uso local](../README.md#coletar-binance-spot)

## Fase 1.2 — Real-Time Market Data

- Coletor WebSocket assíncrono e configurável em
  `src/quantcore/market_data/{websocket,streaming}.py`, exposto pelo comando
  `python -m quantcore.market_data stream`. A assinatura precede a recuperação
  REST. Filas limitadas, reconexão com jitter, supervisão e logs JSON operam
  no processo. [Uso local](../README.md#coleta-contínua)
- O SQLite v2 migra a base da Fase 1.1, mantém leituras OHLCV v1 e grava
  OHLCV v2 com relógios independentes. Consultas têm recorte e limite.
  A recuperação trabalha por páginas, mantém lacunas pendentes entre
  reinícios e registra divergências REST/WebSocket. O limitador REST é
  compartilhado pelos clientes do processo. [Contratos](DATA_CONTRACTS.md)
  · [ADR 0003](adr/0003-binance-spot-streaming.md)
- Gate em Windows com Python 3.14.4. O comando
  `.\.venv\Scripts\python.exe scripts/check.py` encerrou com código 0.
  Passaram **149 testes**, incluindo 29 casos novos sem rede, Ruff lint e
  formatação, mypy, pip check e a validação de 19 perfis e oito referências
  de skills. O comando `stream --help` exibiu os parâmetros de operação.
- Smoke público `.\.venv\Scripts\python.exe scripts/smoke_binance_stream.py`
  em 2026-11-30, código 0. Na execução às 07:46 UTC, BTC/USDT 1m persistiu
  **dois finais REST e um final explícito WebSocket** em três chaves únicas,
  reabertas no SQLite temporário. Houve zero falhas de persistência,
  duplicações, lacunas e eventos inválidos nessa execução. Para o candle de
  abertura 07:46 UTC, a exchange marcou o evento às 07:47:00.029 UTC, o
  recebimento local ocorreu às 07:46:49.607039 UTC e a disponibilidade às
  07:46:49.607268 UTC. A amostra REST de relógio informou **+10.427,1 ms**.
- Smoke público legado `.\.venv\Scripts\python.exe scripts/smoke_binance.py`
  às 07:49 UTC, código 0. O catálogo retornou 1.381 símbolos. Cinco candles
  finais de BTC/USDT 1m foram persistidos em três páginas. O replay conservou
  as cinco linhas, sem lacunas no recorte.
- A reconexão, o timeout, o aviso de encerramento, a saturação e os gaps
  foram exercitados na suíte determinística. O smoke constatou a coleta com
  a conexão ativa. REST reconstrói finais com carência padrão de 30 segundos,
  sujeita à publicação da Binance. Limites locais cobrem o processo.
  O banco mantém a observação corrente e divergências auditadas.
