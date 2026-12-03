# F2.4 — revisão integrada

Revisão pelo implementador em 2026-12-03; não houve revisão independente.
Os contratos e fórmulas estão em [modelos quantitativos](../QUANTITATIVE_MODELS.md)
e no registry. O escopo inclui OI publicado e derivado, funding aplicado e
anunciado, basis, três populações long/short, liquidações observadas e
relações descritivas. [Auditorias e dados reais](phase2.4-market-smoke.md)
registram proveniência, verificações e limites das coletas.

O replay incremental de OI, funding e ratios foi comparado diretamente ao
cálculo em lote em cada prefixo e corte, com fixtures sintéticas. Observações
não persistidas ou posteriores ao corte são rejeitadas. Liquidações com mesmo
evento e conteúdo numericamente igual são deduplicadas; sem identificador de
ordem, eventos distintos idênticos não podem ser distinguidos. Correlações e
outras funções de lote recebem pares ou janelas explícitas; não se afirma
paridade incremental para essas funções. Resultados não representam sinais,
causalidade ou retorno garantido.

Benchmark real: `./.venv/Scripts/python.exe scripts/benchmark_derivatives_real.py
--db .artifacts/audit-2.4/stream.sqlite`, Windows 11, Ryzen 9 7900X,
Python 3.14.4, 10 repetições, SQLite local congelado com integridade ok:
50,52 execuções/s, p50 19,7242 ms, p95/p99 20,6776 ms, CPU 0,1875 s,
pico Python rastreado 661.696 bytes. Cada execução inclui leitura, validação
SQLite, 118 pares mark/index e duas liquidações BTC; não mede ingestão online.
Dez amostras não sustentam inferências robustas sobre cauda.

Benchmark sintético separado: `./.venv/Scripts/python.exe
tests/benchmark_derivatives.py`, OI pré-construído; 10 repetições para
128/512/2048 observações: 124.662/122.996/114.214 observações/s,
p50 1,0139/4,1455/17,315 ms, p95 e p99 1,1063/4,2118/22,2039 ms,
CPU 0/0,046875/0,1875 s e picos Python 25.678/99.338/416.330 bytes.
Resolução do relógio de CPU e tamanho da amostra limitam a interpretação;
nenhum resultado demonstra capacidade sustentada.

O consumo confirmatório geral de candles Spot permanece bloqueado pelo
problema histórico da F1.6. O smoke Spot/Futures qualifica apenas o snapshot
sem conflitos documentado, não libera o consumidor genérico. O feed de
liquidações é amostral, e silêncio não comprova ausência. A ausência de
anúncios reais pareáveis impede alegar validação real do pareamento de funding.
Estas limitações acompanham os resultados e não são substituídas por fixtures.

Gate final: `./.venv/Scripts/python.exe scripts/check.py`, Python 3.14.4,
Ruff lint e formato, mypy, 486 testes, pip check e validação estática de 19
perfis e oito referências de skills. Evidência de execução registrada no
estado operacional. O código e a documentação seguem na branch de F2.4;
integração com main não é alegada.
