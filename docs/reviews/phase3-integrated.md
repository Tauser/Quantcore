# Relatório integrado da Fase 3 — inteligência de mercado

Fecha a F3 (03.1–03.6) na `main`. Critério do [gate F3](../governance/GATES.md#gates-integrados):
evidências, falsos positivos, abstenção, fusão sem duplicação e replay. A F3 descreve
o mercado; **não demonstra eficácia preditiva**, e nenhum escore é probabilidade.

## Motores e requisitos

| Requisito | Incremento | Entrega | Limites principais |
| --- | --- | --- | --- |
| MI-01 Smart money | [03.2](phase3.2-smart-money-liquidity.md) | Pressão, absorção, acumulação/distribuição e divergência spot/futures | Fluxos externos (ETF, stablecoins, carteiras e exchanges) só como contrato ausente |
| MI-02 Liquidez | [03.2](phase3.2-smart-money-liquidity.md) | Profundidade, resiliência, sweep e liquidações observadas | Liquidações amostradas; sem mapa estimado |
| MI-03 Derivativos | [03.3](phase3.3-derivatives-intelligence.md) | Funding, premium, posicionamento, preço×OI, extremos, alavancagem, deslocamento simultâneo, fragilidade e squeeze/cascata (hipótese) | USD-M `research_only` (ADR 0008); vencimentos sem fonte |
| MI-04 Anomalias | [03.4](phase3.4-anomaly-cross-venue.md) | Spike, stop hunt, FVG, transiente, add/cancel, espelhado e Binance × OKX | Taxas reais de microestrutura pendentes; FVG 1m pouco seletivo |
| MI-08 Sessões e eventos | [03.5](phase3.5-sessions-events.md) | Fusos IANA, convenções, calendários NYSE/TSE versionados e atividade de sessão | LSE fora; calendários conhecidos só a partir de 2026-12-06 |
| MI-09 Fusão | [03.6](phase3.6-market-fusion.md) | Fusão v1 com abstenção, ranking comparável, dependência e sensibilidade | Nunca ranqueou dado real na v1 (uma população só) |
| Regimes (base) | [03.1](phase3.1-regimes.md) | Tendência, momentum, volatilidade, níveis, rompimento, divergência e MTF | Correlação, rotação e dominância bloqueadas |

## Critérios do gate F3

- **Evidência rastreável**: `MarketEvidence` versionada, com entradas, janela,
  disponibilidade, validade, parâmetros e referências. Fingerprint por evidência e
  por relatório de fusão.
- **Abstenção**: todos os motores se abstêm com qualidade explícita (`warm_up`,
  `gap`, `stale`, `insufficient`, `unavailable`, `domain`). A fusão registra cada
  motivo e lista o que falta.
- **Fusão sem duplicação e sem leakage nos cenários testados**:
  - republicação exata e ordem de entrada não mudam o relatório;
  - proxies da mesma população e variantes de parâmetro contam uma vez;
  - evidência posterior ao corte não é lida;
  - a mesma população não sustenta sozinha um ranking.

  Testes sintéticos e checagens em 297 cortes reais. Limite: sem `known_at`, a
  garantia supõe stores append-only por `as_of` (B4 da 03.6).
- **Ranking comparável**: só entre elegíveis com o mesmo horizonte e cobertura dentro
  da tolerância. Exercitado em testes e no what-if real.
- **Falsos positivos**: registrados por motor nos checkpoints da 03.2–03.5 e, na
  fusão, pela tabela descritiva de sinal contra retorno do smoke.
- **Replay determinístico**: em todos os motores e na fusão, também com o contexto
  Decimal do chamador alterado.

## Dependências da F8

- Fluxos externos (MI-01): ETF, stablecoins, carteiras e netflow de exchanges.
- Vencimentos de futuros datados e opções (MI-03).
- Fontes de horário para outras bolsas (MI-08), como LSE, e o calendário econômico.
- Macro, on-chain, notícias e IA (MI-05–07) e a fusão de contexto da 08.5, que
  estende os fatores e as dimensões de risco da fusão v1.

## Hipóteses para a F5

As hipóteses estão em [RESEARCH_HYPOTHESES.md](../RESEARCH_HYPOTHESES.md).

- **EH-03** (funding/OI × squeezes): exposições preparadas na 03.3. A fusão trata
  squeeze/cascata compatível como risco `high` sem validação. A F5 deve testar se
  isso se justifica.
- **EH-05** (sweeps/stop hunt/SMC): definições e controles na 03.4. As taxas reais
  dependem de coleta com relógio qualificado.
- **EH-04** (surpresas macro): depende do calendário econômico da F8. A janela de
  evento da fusão já consome `ScheduledEvent` com `known_at`.
- **Fusão**: o índice direcional e os cenários são hipóteses de pesquisa. No smoke
  (what-if), os ranqueados não concordaram com o retorno seguinte além do acaso.
  Pesos, limiares e o papel de derivativos e anomalias só mudam com nova versão,
  depois da 05.1 (replay causal com `known_at`) e da 05.4 (event study).

## Pendências transversais

- Tempo de conhecimento no contrato de evidência (05.1).
- Coleta longa e simultânea de trades, book e velas, para a fusão ter populações
  independentes em dado real.
- Taxas reais de microestrutura e relógio do PC com NTP.
- Notas de limitação gravadas em `contradictions` pelos motores (separar num campo
  próprio).
- Embargo entre desenvolvimento e holdout na medição de dependência.

## Decisão

Gate F3 aprovado em 2026-12-06 para pesquisa, com escopo e limites explícitos.

- O gate do Windows passou com 899 testes rastreados, mypy em 111 arquivos, Ruff e
  pip check. A revisão independente da 03.6 não deixou bloqueante pendente.
- A F4 pode consumir as evidências e a fusão v1 como insumo descritivo
  `research_only`.
- Nenhuma regra de estratégia pode tratar índice ou ranking como probabilidade ou
  como sinal validado antes da F5.
