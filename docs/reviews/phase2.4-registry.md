# F2.4 — Catálogo de métricas

2026-12-03. O registro `derivatives_registry.REGISTRY` identifica versão,
fórmula, unidade, cobertura e ponto de entrada das famílias de OI,
funding, basis, ratios, liquidações e relações. O teste de integridade
verifica os pontos de entrada.

O gate `./.venv/Scripts/python.exe scripts/check.py` passou com 483 testes,
Ruff, mypy, pip check e verificação estática de 19 perfis e oito skills.
Os smokes de basis Spot/Futures e mark/index foram repetidos com sucesso.
O executor revisou a mudança.

O gate integrado da F2.4 permanece pendente. A documentação e os testes
devem ser confrontados com todos os critérios da
[especificação](../roadmap/prompts/02.4-derivatives-metrics.md), incluindo
paridade incremental e qualificações para consumidores.

O replay incremental de OI, funding e ratios foi comparado ao lote com os
mesmos eventos e cortes, usando fixtures sintéticas. Um evento rejeitado
não altera o estado. A memória tem limite explícito. O gate seguinte passou
com 486 testes. Os demais métodos ainda exigem verificação integrada.
