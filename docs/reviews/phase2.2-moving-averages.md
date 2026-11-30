# F2.2 — Verificação do recorte de médias e MACD

2026-11-30 (America/Sao_Paulo), branch `codex/technical-indicators` a partir de
`0548efd`. O gerente implementou e revisou o recorte. As duas delegações
atingiram o limite de uso do runtime antes de entregar código. A revisão
desta entrega foi do próprio implementador.

SMA, EMA, WMA, RMA, DEMA, TEMA, HMA e MACD possuem fórmulas v1, parâmetros,
unidades e inicialização documentados. Testes sintéticos cobrem referências
manuais, aquecimento, replay em lote, paridade, três componentes do MACD,
parâmetros inválidos, lacunas e a equivalência entre um candle ainda
indisponível e sua ausência nas decisões seguintes.
[Convenções](../QUANTITATIVE_MODELS.md#indicadores-técnicos-v1-disponíveis)

## Gate e dados reais

O gate `./.venv/Scripts/python.exe scripts/check.py` passou no Windows,
Python 3.14.4, com 336 testes, Ruff lint e formato, mypy, pip check e
verificação estática de 19 perfis e oito skills.

`./.venv/Scripts/python.exe scripts/smoke_indicators.py --snapshot <jsonl>`
validou SMA e EMA de período 3 sobre os snapshots BTCUSDT e ETHUSDT da
[auditoria 1.6](phase1.6-market-data.md#smoke-real-e-gate). No corte
2026-11-30 15:40:07.843205 UTC, cada ativo produziu 114 valores em 59 candles
de 1m e 18 valores em 11 agregados completos de 5m. Os quatro candles
restantes de cada ativo formavam uma janela de 5m incompleta. A comparação
usou soma aritmética e forma expandida da EMA, com tolerância absoluta
de `1e-40`. O smoke também preservou a disponibilidade dos insumos.

## Benchmark sintético

`./.venv/Scripts/python.exe tests/benchmark_indicators.py`, MACD padrão,
AMD Ryzen 9 7900X, Windows 11 e Python 3.14.4. A memória é o pico de alocações
Python do motor em passagem separada, com candles pré-criados.

| Candles | Atualizações/s | p50 µs | p95 µs | p99 µs | Pico alocado B |
| ---: | ---: | ---: | ---: | ---: | ---: |
| 64 | 11.107 | 86,6 | 146,4 | 187,3 | 25.996 |
| 256 | 4.281 | 238,1 | 375,4 | 518,7 | 129.712 |

Para 256 candles, foram 0,060 s de parede e 0,063 s de CPU. A medição de 64
candles ficou abaixo da resolução observada do relógio de CPU. A execução
local cobre prefixos curtos, com custo crescente por atualização.

## Próximo recorte

A F2.2 permanece em andamento. Faltam os indicadores restantes de
tendência, momentum, volatilidade e volume, incluindo os modos de VWAP e a
projeção de Ichimoku. Retomar pelo catálogo da F2.2 e fechar com o gate
integrado do incremento. A F2.3 depende desse fechamento e de
microestrutura causalmente elegível.
