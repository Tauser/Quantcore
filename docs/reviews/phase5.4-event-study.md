# F5.4 — Event Study inicial (checkpoint, revisão e smoke)

Prompt: [05.4-event-study-initial.md](../roadmap/prompts/05.4-event-study-initial.md). Referência:
[EVENT_STUDY.md](../EVENT_STUDY.md). Estado: implementado, revisado e com gate aprovado; publicação
pendente de aprovação do usuário.

## Entrega
`quantcore.eventstudy`: protocolo pré-registrado e congelado por hash, amostra point-in-time com
exclusões de vocabulário fechado, controles pareados (sessão, tipo de dia, volatilidade, volume,
tercis só do desenvolvimento), clusters temporais, bootstrap estacionário, placebos, sensibilidade,
correção Holm/BH por família, holdout com embargo e veredito apoio/refutação/inconclusão, com teto
`exploratory` para dados reconstruídos, retrospectivos ou não qualificados. Estudos: EH-03 (protocolos
prontos, não avaliável: USD-M com 48 h), EH-05 (stop hunt e FVG) e SES-01 (abertura NYSE).

## Testes
`tests/test_eventstudy.py`: 49 testes sintéticos (contrato, janelas e lacunas, estatística à mão,
efeito plantado apoiado, nula e refutação, efeito só no desenvolvimento, direção negativa e bilateral,
tetos de grau, exclusões, pré-freeze, `known_at` tardio, orientação, família, adaptadores).

## Revisão independente (subagente, sem revisor humano, 2026-12-08)
Quatro bloqueantes, todos corrigidos com teste:
1. `event_id` deduplicado sem a chave da série: o SES-01 usava 1 de 5 símbolos e o JSON mostrava 220
   eventos. Agora `(key, event_id)` e o id do calendário leva a chave.
2. A guarda de sobreposição só via eventos retidos; agora segue todos os eventos atribuídos, ordenados
   por `t0`, e vale por horizonte (também para a sensibilidade).
3. A replicação no desenvolvimento não exigia `min_clusters`; agora exige.
4. SES-01 confundia dia útil com fim de semana: foi adicionado o controle `daytype`; o desenho segue
   fracamente identificável (eventos diários não deixam controle de dia útil no bloco da sessão) e
   isso está declarado.
Não bloqueantes corrigidos: filtro dos controles contra o `t0` do placebo, proteção de `event_time`,
`min_retained_share`, digest com orientação e hash por candle, rebaixa para `exploratory` se o
congelamento for depois do início do holdout, caveats. Abertos: p do bootstrap vs. tamanho da família
(`m/(1+R)`), placebos vizinhos compartilham controles, `confidence` e `alpha` não ligados.

## Smoke (research only, retrospectivo, reconstruído)
`scripts/smoke_event_study.py`, saída em `.artifacts/phase5.4/smoke-event-study.json`. 60 dias de
velas Spot 5m de cinco símbolos (2026-10-06 a 2026-12-05); desenvolvimento até 11-11, embargo 1 dia,
holdout 11-12 a 12-05. Reprodução idêntica nos três estudos.

| Estudo | Eventos | Holdout retido | Clusters | Veredito |
| --- | --- | --- | --- | --- |
| SES-01 abertura NYSE | 220 (44 por símbolo) | 34 de 80 | 15 < 20 | inconclusivo (exploratório) |
| EH-05 stop hunt | 48 | 16 de 19 | 14 < 20 | inconclusivo (exploratório) |
| EH-05 FVG | 2.042 | 13 de 823 | 13 < 20 | inconclusivo (exploratório) |

Leitura: nenhum estudo tem amostra para apoiar ou refutar; os placebos não rodaram (clusters
insuficientes). O FVG está quase sempre ligado (poucos controles) e o efeito de desenvolvimento do
SES-01 não é evidência (confusão com dia útil, estudo retrospectivo). EH-03 não foi avaliável: 48 h de
USD-M, `research_only`; é preciso coletar ao menos cerca de 30 dias prospectivos de funding, OI,
liquidações e book. Nada foi inventado nem afrouxado.

## Gate (Windows, Python 3.14.4)
`python scripts/check.py`: validação do harness, Ruff lint e formato, mypy em 149 arquivos, 1.226
testes (1.186 rastreados mais 40 dos `utc_*` não rastreados), pip check. Gate F5 consolidado em
[phase5-integrated.md](phase5-integrated.md).

## Pendências
Coleta prospectiva (observada, qualificada) para EH-03 e para um holdout confirmatório; book e trades
para EH-05; mais de 20 clusters de holdout; fontes F8 para EH-01/02/04/06.
