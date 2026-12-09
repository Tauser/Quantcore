# Checkpoint 08.5 — Fusão contextual e estudos ampliados

Estado: `implemented` (sem commit). Referência: [CONTEXT.md](../CONTEXT.md) ·
[Gate F8](phase8-integrated.md).

## Entrega
`quantcore.context` (fusão contextual com pesos congelados), protocolo e adaptador do EH-04 no
Event Study Engine, estados verificados de EH-01/02/04/06 em `EXTENSIONS`, relatório contextual com a
camada de IA, gate F8.

## Evidências
- 15 testes sintéticos novos (12 da fusão e dos adaptadores + 3 da revisão): pesos congelados por hash e recusa de pesos posteriores à avaliação, um
  voto por população, futuro descartado, abstenção com motivos, contradição, risco de evento só com
  data listada antes do corte, ranking com cobertura comparável, adaptadores com as convenções,
  protocolo EH-04 congelável e eventos com a premissa de horário declarada.
- Smoke (offline, dados reais dos stores): EH-04 em 5 ativos e 60 dias de candles 5m, quatro releases
  (CPI 2026-10-14 e 11-10, payroll 11-06 e 12-04), 20 eventos: veredito `inconclusive`, como o
  desenho exige (retrospectivo, reconstruído, poucos releases). Fusão contextual de BTC: leitura
  desfavorável (-0,28) com macro, cadeia e notícias cobertos e mercado ausente, risco de evento elevado
  (release listado nos próximos 3 dias), sem contradição; relatório em PT validado pela camada de IA
  (fallback determinístico, nenhum modelo).

## Revisão independente (subagente, sem revisor humano)
3 bloqueantes corrigidos com teste: o release do próprio dia ficava fora da janela de risco de evento
(agora a data cobre o dia UTC inteiro), pesos zero em todas as famílias direcionais geravam divisão
indefinida (abstenção `no_weighted_directional_evidence`) e o ranking dependia da ordem da entrada
(agora agrupa por famílias direcionais, pesos, corte e horizonte, com empates no mesmo posto).
Corrigidos também: leituras divergentes da mesma população viram voto neutro, fuso do congelamento
normalizado para UTC. Limites registrados: CPI e M2 comparados por nível (viés declarado), família só
neutra conta como coberta, o horário 08:30 ET (CPI e payroll, BLS) é premissa, o congelamento do EH-04
é retroativo.

## Pendências
Convenções de direção e pesos não validados; sem dados prospectivos para avaliar a fusão fora da
amostra; EH-01/02/06 não avaliáveis.
