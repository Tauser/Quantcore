# Gate 2.1 — Fundação quantitativa

2026-11-30 (America/Sao_Paulo). Branch `codex/quantitative-foundation`, baseada
no checkpoint 1.6 `ccd756a`. A implementação separou contratos, fórmulas
e janelas. O gerente revisou a integração. Um revisor sem participação
na implementação auditou causalidade, precisão e o smoke.

- Uma entrada futura pré-carregada alterava a qualidade de uma janela com
  a mesma evidência visível. Depois da correção, a cobertura considera
  apenas posições disponíveis no corte, com teste diferencial entre replay
  e ingestão. Uma janela só pode avançar para cortes iguais ou posteriores.
- O smoke aceitava um corte posterior ao auditado. Os dois SHA-256 do
  gate 1.6 agora determinam a série e o corte do smoke. Um arquivo de hash
  desconhecido foi rejeitado na execução.
- Os testes sintéticos cobrem validação e roundtrip dos contratos, casos
  manuais, precisão, empates, domínio, extremos e determinismo dos cálculos.
  A paridade de lote e atualização incremental foi comparada a médias de
  referência calculadas separadamente.

## Gate e smoke

`./.venv/Scripts/python.exe scripts/check.py` passou no Windows com Python
3.14.4. Ruff lint e formato, mypy, 320 testes, pip check, 19 perfis e oito
referências de skills passaram. A verificação de perfis foi estática.

`scripts/smoke_quantitative.py --snapshot <jsonl>` conferiu 55 médias de
cinco fechamentos por ativo e quatro resultados de warm-up por ativo.
Usou 59 candles finais de BTCUSDT e 59 de ETHUSDT do
[snapshot USD‑M da auditoria 1.6](phase1.6-market-data.md#smoke-real-e-gate).
O corte foi 2026-11-30 15:40:07.843205 UTC. Comparação independente com
Decimal passou para as 110 médias. Os cálculos demonstram a aquisição
histórica no corte auditado. O smoke não estabelece cobertura contínua.

## Benchmark sintético

`./.venv/Scripts/python.exe tests/benchmark_quantitative.py --events 1000`.
Windows 11, Python 3.14.4, AMD Ryzen 9 7900X. Uma rodada de 1.000 amostras
por tamanho, com média móvel. O pico de alocação Python foi medido numa
rodada separada, excluindo criação das amostras e armazenamento de latências.

| Janela | Atualizações/s | p50 µs | p95 µs | p99 µs | CPU s | Pico alocado B |
| --- | ---: | ---: | ---: | ---: | ---: | ---: |
| 16 | 18.878 | 48,8 | 72,3 | 107,0 | 0,047 | 6.900 |
| 64 | 6.790 | 150,8 | 159,5 | 213,1 | 0,141 | 15.418 |
| 256 | 2.169 | 565,5 | 620,5 | 833,1 | 0,469 | 57.538 |

A medição cobre alocações rastreadas e a carga local da média. Carga
sustentada, RSS, operação contínua e métricas mais custosas exigem
medição própria.

## Decisão

F2.1 verificada dentro da fronteira de insumos qualificados, com 19 métricas
v1 e janelas fixas. Próximo incremento elegível é 2.2. As restrições do
gate 1.6 seguem aplicáveis. F2.3 depende da correção causal de microestrutura
e da comprovação dos datasets necessários.
