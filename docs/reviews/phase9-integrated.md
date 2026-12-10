# Gate F9 e relatório consolidado F0–F9

Estado: **backend headless entregue e operável no PC Windows declarado, para pesquisa e simulação**.
Nenhuma execução real, nenhum resultado aprovado para dinheiro real. Gate no Windows (Python 3.14.4,
SQLite 3.50.4): Ruff, mypy, 1.414 testes, `pip check`.

## Critérios do gate F9

| Critério | Evidência |
| --- | --- |
| Backend verificável e operável | API loopback, scripts de instalar/subir/health/parar/backup/restore, teste integrado ingestão → API |
| Segurança | token + loopback, falha fechada, revisão independente com bloqueantes corrigidos ([09.2](phase9.2-security.md), [SECURITY](../SECURITY.md)) |
| Recuperação | crash e disco cheio ([09.3](phase9.3-storage.md)), journal paper atômico (F7), backup verificado e restaurado |
| Capacidade | [soak de 1 h](phase9.3-soak.md), carga da API (600 req, p95 ~280 ms), benchmark de storage |
| Documentação e limites | [API](../API.md), [operação](../OPERATIONS.md), esta lista |

## Fases

| Fase | Entregue | Principais limites |
| --- | --- | --- |
| F0–F1 | fundação, dados Binance Spot e USD-M, streaming, confiabilidade, microestrutura | USD-M `research_only` (ADR 0008); 68 candles legados fora de ordem sem original |
| F2 | métricas, 44 indicadores, order flow, derivativos, feature engine PIT | prova UTC USD-M pendente (aceita) |
| F3 | regimes, smart money, derivativos, anomalias, sessões, Market Fusion v1 | v1 abstém em cortes reais; microestrutura sem taxas reais |
| F4 | estratégias de referência e Risk Engine | nenhuma eficácia demonstrada |
| F5 | replay causal, simulador de execução, desempenho, event study | resultados exploratórios; sem dado observado confirmatório |
| F6 | busca, walk-forward, holdout, registry | nenhuma estratégia aprovada |
| F7 | paper trading e monitoramento | todas as contas `exploratory`; sem book ao vivo |
| F8 | macro, on-chain, notícias, IA, fusão contextual, matriz [MI-01 a MI-10](phase8-integrated.md) | consenso, ouro, on-chain avançado, fornecedor de notícias e provedor de IA ausentes |
| F9 | API, SSE, segurança, observabilidade, backup, soak, scripts | só Windows; sem auditoria de CVEs externa |

## Entregue, bloqueado e planejado

- **Entregue:** o descrito acima, como software de pesquisa e simulação local.
- **Bloqueado por dado ou fonte:** consenso de mercado, ouro LBMA, métricas on-chain avançadas,
  fornecedor de notícias licenciado, GDELT estável, estudos EH-01/02/06, validação fora da amostra de
  estratégias e da fusão, aprovação de qualquer estratégia.
- **Planejado, fora do escopo autorizado:** interface, dispositivos (Raspberry, ESP), serviço público,
  dinheiro real, Linux/ARM64, soak de 24 h, WAL (depende de atualizar o SQLite).

## Riscos remanescentes

Quem usa a conta do PC lê o `.env`; sem criptografia em repouso; leituras de contexto, notícias e
cadeia crescem com o histórico; o validador de IA é por palavras e números (best effort); a fonte
única de mercado é a Binance.

## Encerramento

Com a integração desta entrega termina a autorização das fases 2 a 9
([ADR 0007](../adr/0007-governanca-e-execucao.md)). Nada além disso foi iniciado.
