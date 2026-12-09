# Gate F8 — Matriz de inteligência de mercado (MI-01 a MI-10)

Estado do gate: **aprovado para pesquisa, com lacunas reais documentadas**. Nada aqui é sinal,
previsão ou resultado confirmatório. Fontes opcionais ausentes ficam explícitas.

| MI | Fonte | Implementação | Cobertura real | Evidência | Bloqueio / lacuna |
| --- | --- | --- | --- | --- | --- |
| MI-01 Smart Money | trades e book coletados (F2.3) | 3.2 `flow_*` | só janelas coletadas; fluxos externos ausentes | [3.2](phase3.2-smart-money-liquidity.md) | ETF/stablecoin/carteiras: não qualificados (8.3 `flows`) |
| MI-02 Liquidez | book (F2.3) | 3.2 | profundidade e resiliência amostrais | [3.2](phase3.2-smart-money-liquidity.md) | book ao vivo contínuo não coletado |
| MI-03 Derivativos | USD-M (F1.4/2.4) | 3.3 | `research_only` (ADR 0008) | [3.3](phase3.3-derivatives-intelligence.md) | vencimentos e opções sem fonte |
| MI-04 Anomalias | candles, OKX Spot (ADR 0009) | 3.4 | candles; microestrutura sem taxas reais | [3.4](phase3.4-anomaly-cross-venue.md) | relógio qualificado para coleta longa |
| MI-05 Macro | FRED/ALFRED (chave fora do Git) | 8.1 `macro` | 13 de 14 datasets; vintages reais | [8.1](phase8.1-macro-intelligence.md) | ouro LBMA indisponível; consenso inexistente (surpresa indisponível); só EUA |
| MI-06 Bitcoin | mempool.space | 8.2 `onchain` | 60 blocos observados, sem reorg real | [8.2](phase8.2-bitcoin-onchain.md) | avançadas (MVRV, SOPR, fluxos...) `not_qualified`; sem Bitcoin Core |
| MI-07 Notícias | SEC, Fed, BCE (RSS); GDELT | 8.3 `news` | 3 fontes oficiais; GDELT 429 | [8.3](phase8.3-news-events.md) | agregador intermitente; sem fornecedor licenciado; fluxos não qualificados |
| MI-08 Sessões/eventos | calendários oficiais NYSE/TSE; releases FRED | 3.5 + 8.1 + 8.5 `upcoming_events` | releases listados desde a coleta | [3.5](phase3.5-sessions-events.md) | LSE fora; histórico de calendário retrospectivo |
| MI-09 Fusão | evidências das famílias | 3.6 v1 + 8.5 `fusion-context/v1` | v1 abstém em cortes reais; contextual cobre macro, cadeia e notícias | [3.6](phase3.6-market-fusion.md) · [8.5](phase8.5-context-studies.md) | convenções e pesos não validados; sem OOS prospectivo |
| MI-10 Event Study | candles + eventos | 5.4 + EH-04 (8.5) | EH-04: 4 releases em 60 dias | [5.4](phase5.4-event-study.md) · [8.5](phase8.5-context-studies.md) | todos `inconclusive`; EH-01/06 não avaliáveis, EH-02 com amostra de dois |

## Critérios do gate F8

| Critério | Evidência |
| --- | --- |
| Vintages | 8.1: valor inicial x revisado, leitura as-of reproduzível, datas sem hora tratadas de forma conservadora |
| Reorgs | 8.2: cadeia canônica as-of, reorgs sintéticos (um e dois blocos, volta), nenhum reorg real observado |
| Calendário | 3.5 + 8.1 + 8.5: previsto, conhecido e ocorrido; data listada depois é retrospectiva |
| Notícias | 8.3: tempos separados, dedup, versões e correções, verificação por fontes independentes, conteúdo externo como dado |
| IA | 8.4: relatórios citados e validados, fallback determinístico, sem autoridade financeira; nenhum modelo executado |
| Fusão | 8.5: famílias, pesos congelados, um voto por população, abstenção, contradições |
| Estudos | 8.5: protocolo EH-04 definido em código e executado com congelamento retroativo, exploratório (inconclusivo); demais com motivo |

Gate no Windows (Python 3.14.4) registrado no [STATE](../execution/STATE.md). Revisões independentes
(subagentes, sem revisor humano) em 8.1 a 8.4 corrigiram 10 bloqueantes com teste; a da 8.5 corrigiu 3 (total de 13).

## Lacunas reais (nenhuma preenchida com evidência inventada)
Consenso de mercado; ouro LBMA; métricas on-chain avançadas; fornecedor de notícias licenciado e GDELT
estável; Bitcoin Core; histórico prospectivo de blocos, mempool e notícias; validação OOS da fusão
contextual; book ao vivo; provedor de IA real (exige autorização).
