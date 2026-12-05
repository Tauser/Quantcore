# Requisitos

O [prompt de origem](INITIAL_PROMPT.md) define os objetivos do produto. Os identificadores abaixo organizam os critérios verificáveis. O [status](PROJECT_STATUS.md) registra o que foi implementado e validado.

| ID | Requisito | Aceite |
| --- | --- | --- |
| F0-01 | Projeto Python 3.14 com pacote `src/quantcore` e configuração por ambiente. | Ambiente virtual executa o pacote e as verificações usando as dependências registradas. Configuração inválida falha explicitamente. |
| F0-02 | Backend headless, API-first e factory de composição. | `GET /api/v1/health` responde ao teste HTTP local. `GET /api/v1/openapi.json` descreve a API versionada. As interfaces de documentação interativa ficam desabilitadas. |
| F0-03 | Contratos fundamentais, UTC e exatidão decimal. | Testes exercitam imutabilidade, serialização, precisão e rejeição de valores fora das invariantes do [contrato](DATA_CONTRACTS.md). |
| F0-04 | Logs estruturados e verificação local. | Logs da aplicação são JSON com timestamp UTC. O verificador executa Ruff, mypy, pytest e pip check no ambiente virtual, com suíte padrão independente de rede. |
| F0-05 | Governança técnica e registro de evidências. | Rastrear o escopo no backlog, documentar a arquitetura, indicar agentes e skills e registrar revisão, resultados e limitações. |

## Requisitos transversais

- Tratar preços, quantidades monetárias e valores financeiros contratuais como `Decimal` exato. Serializar em JSON como texto e rejeitar floats, booleanos e valores não finitos.
- Normalizar timestamps conscientes de fuso para UTC. Manter identificadores, referências de origem e versões suficientes para reproduzir decisões.
- Usar dados sintéticos apenas em testes explicitamente identificados. Relatórios de mercado devem citar entradas observadas e apontar ausências.
- Tratar score técnico como score. Qualquer probabilidade publicada exige calibração estatística e evidência.
- Manter o produto de pesquisa e simulação headless nesta etapa. Entregas futuras dependem dos critérios de saída no [roadmap](roadmap/ROADMAP.md) e da ordem do [backlog](roadmap/BACKLOG.md).

## Inteligência multidimensional planejada

| ID | Motor e escopo funcional | Aceite planejado |
| --- | --- | --- |
| MI-01 | **Smart Money Intelligence Engine** — Order Flow, Cumulative Volume Delta, order book imbalance, absorção, Volume Profile, liquidity sweeps, acumulação e distribuição. Fluxos institucionais, movimentações de baleias, fluxos de ETFs e stablecoins, entradas e saídas de corretoras e divergências spot/futuros. | Reproduzir métricas em janelas e por instrumento com lado agressor e unidades documentados. Qualificar atribuições a entidades, heurísticas e dependência de rótulos. |
| MI-02 | **Liquidity Intelligence Engine** — spread, profundidade, impacto, resiliência e fragilidade da liquidez. Liquidações observadas e concentrações estimadas. | Demonstrar integridade do book, tratamento de gaps e cobertura por mercado. Publicar metodologia e incerteza de mapas com evidências separadas por natureza. |
| MI-03 | **Derivatives Intelligence Engine** — Open Interest, Funding Rate, Long/Short Ratio, Mark Price, Index Price, Futures Basis, alavancagem estimada, vencimentos de opções e futuros, cascatas de liquidação, long e short squeezes. | Registrar unidades, denominadores, convenções e horários por exchange. Distinguir feeds públicos, agregados e estimativas. |
| MI-04 | **Market Anomaly & Manipulation Detection Engine** — anomalias entre exchanges, padrões compatíveis com spoofing, layering e wash trading, stop hunts e conceitos SMC/ICT. | Definir padrões mensuráveis e condições de refutação. Testar explicações alternativas e falsos positivos. Atribuição de manipulação exige evidência suficiente. |
| MI-05 | **Global Macro Intelligence Engine** — decisões de juros, inflação, payroll, liquidez global, DXY, Nasdaq, S&P 500, VIX, Treasury Yields, ouro, petróleo, calendário econômico e correlações entre mercados tradicionais e criptoativos. | Identificar série, calendário, metodologia dos proxies, horário de divulgação e vintage. Reproduzir correlações com alinhamento de sessões e dados disponíveis à época. |
| MI-06 | **Bitcoin Blockchain Intelligence Engine** — novos blocos minerados, block height, intervalos entre blocos, mempool, taxas, hashrate, dificuldade, halving, fluxos de mineradores, Exchange Reserves, MVRV, SOPR, NUPL, Realized Price e HODL Waves. | Distinguir dados da cadeia, observações locais e métricas derivadas. Tratar reorganizações, confirmações, cobertura de rótulos e versões de metodologia. Avaliar associações com o mercado pelo MI-10. |
| MI-07 | **News & Geopolitical Intelligence Engine** — notícias financeiras, geopolítica, regulamentações, eventos institucionais, falhas de exchanges e protocolos, insolvências e token unlocks. | Rastrear origem, publicação, atualizações e disponibilidade. Deduplicar republicações, verificar direitos de uso e testar o tratamento de conteúdo externo como dado. |
| MI-08 | **Market Session & Event Intelligence Engine** — eventos econômicos e de mercado, sessões asiática, europeia e americana, abertura e fechamento de mercados tradicionais e fechamentos diários, semanais e mensais. | Versionar calendário por mercado, tratar feriados, horário de verão e revisões. Distinguir agenda prevista e ocorrência observada. |
| MI-09 | **Market Fusion Engine** — cenários, regimes, evidências favoráveis e desfavoráveis, contradições, risco multidimensional, fragilidade de liquidez, ranking de oportunidades, incerteza, qualidade, invalidação e decisão fundamentada de não operar. | Reproduzir a decisão com a mesma versão e corte temporal. Demonstrar controle de dupla contagem, cobertura ausente, divergência entre fontes e abstenção. [Especificação](MARKET_FUSION.md) |
| MI-10 | **Event Study Engine** — avaliação de associações entre eventos e respostas de mercado, inclusive eventos da blockchain. | Registrar hipótese, amostra, janelas, benchmark, controles e exclusões. Reportar estimativa, intervalo de confiança, múltiplos testes e validação fora da amostra. [Protocolo](RESEARCH_HYPOTHESES.md) |

### Regras científicas

- Distinguir observações, estimativas, inferências e hipóteses. Usar apenas a
  cobertura demonstrada por cada fonte pública. Posições privadas de participantes
  ficam fora dos insumos. Mapas de liquidação declaram metodologia, cobertura,
  limitações e incerteza.
- Registrar tempos de evento, publicação, coleta e disponibilidade efetiva. Exigir
  reprodução point-in-time, controles contra data leakage e avaliação fora da amostra.
- Reportar intervalos de confiança e correção para múltiplos testes quando houver
  inferência estatística. Probabilidades exigem calibração e avaliação fora da
  amostra. Associações eventuais, inclusive on-chain, não estabelecem causalidade.
