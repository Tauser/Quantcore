# Plano diretor

O QuantCore é uma infraestrutura headless de pesquisa quantitativa para mercados de criptoativos. O fluxo planejado preserva a procedência das observações, calcula métricas reproduzíveis, avalia sinais e risco, simula execução e expõe os resultados por API. Cada etapa deve conseguir representar dados insuficientes ou condições desfavoráveis.

## Fundação do projeto

A Fase 0 estabelece o projeto Python 3.14, fronteiras dos módulos, contratos fundamentais, configuração, logs, liveness, esquema OpenAPI e rotina de verificação local. O [status do projeto](../PROJECT_STATUS.md) registra a implementação observada e a [validação](../VALIDATION.md) reúne as evidências. Integração com exchanges e demais motores dependem das fases seguintes.

## Sequência de trabalho

1. Converter requisitos do [prompt de origem](../INITIAL_PROMPT.md) em entregas com critérios verificáveis no [backlog](BACKLOG.md).
2. Manter o [roadmap](ROADMAP.md) em ordem de dependência. Usar a evidência da fase anterior e a autorização registrada no [ADR 0007](../adr/0007-governanca-e-execucao.md) antes de começar uma fase.
3. Implementar incrementos com responsabilidade de arquivos definida, testes dos contratos afetados e revisão independente das partes críticas.
4. Registrar decisões arquiteturais em [ADRs](../adr/0001-modular-foundation.md) e atualizar o status com arquivos, comandos, resultados, limitações e próximos itens.

O ambiente inicial é Windows. Linux e ARM64 são alvos de portabilidade futura que exigem validação própria. Interface gráfica, dinheiro real e integração física estão fora do escopo atual.

## Inteligência multidimensional planejada

Indicadores técnicos continuam como uma família de evidências. A pesquisa passa a
cruzar microestrutura, liquidez, derivativos, anomalias, macroeconomia, Bitcoin
on-chain, notícias e eventos. O [registro de fontes](../DATA_SOURCE_REGISTRY.md)
orienta a seleção de dados públicos e gratuitos. Contratações exigem autorização.

Os [dez motores planejados](../REQUIREMENTS.md#inteligência-multidimensional-planejada)
evoluem conforme suas dependências e os gates do [roadmap](ROADMAP.md).
O [Market Fusion Engine](../MARKET_FUSION.md) consolida evidências para pesquisa
e simulação. O [Event Study Engine](../RESEARCH_HYPOTHESES.md) mede associações e
valida hipóteses com recortes temporais reproduzíveis. A Fase 0 e o harness
permanecem preservados. O andamento das fases pode ser consultado no [estado operacional](../execution/STATE.md).
