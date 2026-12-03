# F2.4 — Pareamento e correlação causal

2026-12-03, branch `codex/derivatives-quantitative-metrics`.

O pareamento de funding usa o último anúncio cujo evento antecede a
liquidação e cujo recibo também está disponível até a liquidação.
Exige correspondência de instrumento e instante efetivo, rejeita
liquidações ambíguas e preserva referências. A anualização simples exige
intervalo e duração do ano fornecidos pelo chamador.

A correlação aceita pares explícitos e ordenados. O segundo elemento
de cada par não pode estar no futuro em relação ao primeiro, e ambos
devem estar disponíveis no corte. Uma tolerância máxima é obrigatória.
O resultado carrega as identidades, referências, corte e covariância
populacional. Correlação indefinida permanece ausente.

Os testes sintéticos verificaram pareamento, anúncio recebido após a
liquidação, calendário, regressão temporal e correlação manual.
O gate `./.venv/Scripts/python.exe scripts/check.py` passou com
473 testes, Ruff, mypy, pip check e validação estática do harness.
A revisão foi feita pelo implementador. Não houve smoke real desses
dois métodos. O snapshot anterior continha funding aplicado, mas não
anúncios pareáveis. Basis, populações long/short, liquidações, métricas
complementares e o gate integrado continuam pendentes.
