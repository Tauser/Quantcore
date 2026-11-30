# ADR 0002 — Evidências de mercado e reprodução point-in-time

**Data** 2026-11-30

**Estado** Aceito para planejamento

## Problema

Os motores especializados produzirão dados com latências, revisões, cobertura
e graus de confiança distintos. A fusão precisa evitar sinais duplicados e a
pesquisa precisa reconstruir a informação utilizável na data histórica.

## Decisão

Manter ingestão, evidências, fusão e pesquisa em fronteiras lógicas do monólito
definido no [ADR 0001](0001-modular-foundation.md). Preservar observações e
revisões com disponibilidade explícita. Motores de domínio publicam evidências
versionadas. A fusão agrega por família e deixa lacunas e conflitos rastreáveis.
O Event Study opera offline sobre cortes point-in-time e registra hipóteses,
metodologia, amostra e resultados. Strategy e Risk mantêm suas responsabilidades.

## Alternativas consideradas

- Motores independentes com votos de peso igual. Uma origem replicada em
  vários motores teria influência desproporcional.
- Usar a última revisão de cada série e alinhar pelo horário do evento. Essa
  abordagem descartaria a história da informação disponível e introduziria leakage.
- Implantar serviços separados por domínio. O desenho modular permite testar
  as fronteiras antes de avaliar custos operacionais e requisitos de escala.

## Consequências

Reprodução exige revisões e disponibilidade demonstráveis. Evidência incompleta
pode levar a abstenção. Cada incremento precisa demonstrar procedência,
isolamento temporal e tratamento de lacunas. Persistência, esquemas e
metodologias de agregação serão definidos com o primeiro consumidor aplicável.
