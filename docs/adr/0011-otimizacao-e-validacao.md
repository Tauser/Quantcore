# ADR 0011 — Otimização e validação sem dependência nova (F6)

Aceito em 2026-12-08 (America/Sao_Paulo) para a F6. Revisão exige novo ADR.

## Contexto

O prompt da 06.1 pede Grid e Random Search reproduzíveis e permite otimização bayesiana
"somente com dependência justificada e testes". O da 06.2 pede splits cronológicos,
walk-forward, congelamento antes do holdout, múltiplos testes e um Model Registry. O AGENTS.md
exige ADR para dependência ou abstração nova. O usuário decidiu não armazenar dados de mercado:
a F6 só guarda resultados de experimentos (logs de trials, ledger e registry), nunca candles,
trades ou books.

## Decisão

1. **Sem dependência nova.** Grid e Random usam só a biblioteca padrão (`itertools`,
   `random.Random(seed)`). Espaços são discretos (valores em texto canônico), então a identidade
   de um ponto é exata e hashável.
2. **Otimização bayesiana adiada.** Não há justificativa mensurável: o espaço das estratégias de
   referência é pequeno (≤ dezenas de milhares de pontos), o avaliador é determinístico e barato,
   e um otimizador bayesiano traria dependência numérica pesada, não reprodutível bit a bit entre
   plataformas, sem baseline que mostre ganho. Reabrir com novo ADR se houver espaço grande e
   custo de avaliação alto, medidos.
3. **Seleção nunca por métrica única.** `ObjectiveSpec` exige retorno líquido, risco ou drawdown e
   estabilidade ou custo, com direções fixas por família; gates duros (drawdown, amostra mínima)
   filtram antes. A escolha é a fronteira de Pareto dos factíveis, desempate por menor posto médio
   e depois pelo ponto. Sem factível, não há seleção.
4. **Holdout inacessível à busca.** O avaliador só recebe a janela de desenvolvimento; um resultado
   que declare leitura além do fim aborta a busca (`HoldoutViolation`).
5. **Holdout de toque único.** O walk-forward congela parâmetros por fold; a seleção final é
   congelada por hash antes do holdout; o `HoldoutLedger` encadeado por hash registra toda tentativa
   (aberta, concluída ou negada) e recusa a segunda leitura do mesmo protocolo. Uma leitura que
   falha continua contando como usada.
6. **Veredito por critérios predefinidos.** `approved`, `rejected` ou `inconclusive`: `fail`
   rejeita, amostra insuficiente deixa `undefined` (inconclusivo), dataset reconstruído nunca
   aprova (F5.1). `approved` significa elegível ao paper trading, nunca produção ou dinheiro real.
7. **Model Registry** append-only com cadeia de hash, versões imutáveis e transições
   `research → candidate → approved-for-paper`, `rejected` terminal; cada transição cita o hash do
   veredito, que precisa casar com protocolo, parâmetros e modo do dado.

## Consequências

- Nenhuma alegação de eficácia: o veredito só classifica evidência simulada.
- O custo de múltiplos testes é conservador (Bonferroni pelo número de candidatos e pela família
  declarada); aprovar exige muitas dobras ou poucos candidatos.
- Sem dados observados e qualificados em volume, o resultado esperado é inconclusivo.
