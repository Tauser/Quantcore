# Paper Trading — motor de execução em tempo real (F7.1)

Pacote `quantcore.paper`. Uma conta paper é um ledger virtual alimentado por candles reais
em tempo real. Nenhuma ordem sai do processo: não há credencial, endpoint de conta nem rota
de execução em nenhum módulo. O capital é fictício e todos os limites são declarados.

Decisão do Product Owner (2026-12-08): **dados de mercado não são armazenados**. O candle
vive na janela em memória do motor; o journal guarda só a identidade e o hash de conteúdo
dele. Depois de um restart a janela é refeita a partir do feed (REST público, em memória).

## Módulos

| Módulo | Conteúdo |
| --- | --- |
| `config.py` | `PaperConfig` (conta, capital, instrumentos, `ExecutionModel`, `RiskPolicy`, `GuardPolicy`) com fingerprint; `mode` só aceita `paper` |
| `store.py` | `PaperStore`: SQLite (WAL, `synchronous=FULL`) com journal encadeado por hash e **um** checkpoint atômico; `commit` grava eventos e checkpoint de uma unidade na mesma transação |
| `state.py` | `PaperState`: ledger, simulador, breaker e contabilidade do que já foi processado; sem dados de mercado |
| `guards.py` | `DataGuard`: desconexão, série sem dado, dado velho, book inválido; tudo que não puder ser afirmado bloqueia |
| `engine.py` | `PaperEngine`: ingestão idempotente de candles, decisão, ordens, funding, cancelamento, halt, reconciliação, recuperação |
| `live.py` | único módulo com rede: WebSocket e REST **públicos** de candles da Binance Spot, em memória, com backfill após queda |

Reuso, sem duplicar lógica: Strategy Engine (`StrategyStep` sobre o protocolo `BarView`, que
`ReplayView` e a visão ao vivo implementam), Risk Engine (`evaluate`, breaker, portfólio do
ledger), simulador e ledger da F5.2 (agora com `snapshot()`/`restore()`).

## Unidade de trabalho e atomicidade

Um candle fechado é uma unidade: passo do simulador, decisões, ordens, eventos de journal e
checkpoint são gravados juntos ou nada é gravado. Pontos de falha injetáveis
(`begin`, `after_events`, `before_commit`, `after_commit`) e um teste com morte real do
processo (`os._exit`) mostram que a conta recuperada é idêntica à de uma execução sem
interrupção. Qualquer erro dentro de uma unidade **envenena** o motor (`EngineFailed`): a
memória pode já não coincidir com o store, então só reabrir restaura o último commit.

## Idempotência, ordem e lacunas

| Entrada | Resultado |
| --- | --- |
| mesmo candle de novo (mesmo hash) | `duplicate`, nada muda |
| candle mais antigo que o último | `late`, journal informativo |
| mesma abertura, conteúdo diferente | `conflict`: série bloqueada para decisões até `clear_block`; os candles seguintes continuam sendo aplicados (stops e fills) |
| candle que pula à frente | `buffered` (limite `max_buffer`); ao chegar o que faltava, a cadeia é aplicada em ordem |
| lacuna maior que o buffer | série bloqueada (`gap_unrecovered`); o feed refaz por REST e reentrega; `accept_gap` declara bars não observados e os conta |
| candle fora da grade do timeframe | `off_grid` |
| candle disponível antes do relógio único da conta (ou de lançamento já feito) | `cross_series_late`: recusado antes de qualquer mudança, série bloqueada |

A conta tem **um** relógio. As séries reentregues após um restart entram por
`catch_up`, em ordem de disponibilidade, sem decidir.

## Fail-closed

Uma decisão nova só é tomada se: o motor não está em `halt`, a série não está bloqueada, o
feed reportou conexão, toda série tem dado recente (`stale_after`), nenhum book foi marcado
inválido, o candle tem no máximo `max_decision_age` e a janela tem histórico. Caso contrário
a unidade registra `blocked_by` com os motivos e segue **aplicando o candle** (stops,
ordens vivas e funding continuam). Breaker do Risk Engine, `halt` e a reconciliação falha
(`reconcile_failed`) também bloqueiam; `resume` exige ledger reconciliado. O halt e o
breaker sobrevivem a um restart.

## Admissão de estratégias

`label="registry_approved"` exige `ModelRegistry` com status `approved-for-paper`, as
estratégias da conta dentro do modelo e os fingerprints de política de risco e modelo de
execução iguais aos da aprovação. `label="exploratory"` roda qualquer estratégia, marcada
assim em todo relatório; **nenhuma estratégia está aprovada hoje** (F6).

## Recuperação e verificação

Ao abrir: valida o fingerprint da configuração, restaura ledger (que precisa reconciliar) e
simulador, verifica a cadeia de hashes, exige que o journal de ledger e de ordens seja igual
ao estado materializado e que nenhum evento de conta esteja à frente do checkpoint. Qualquer
divergência é `RecoveryError`.

## Monitoramento e comparação (F7.2)

| Módulo | Conteúdo |
| --- | --- |
| `fleet.py` | `PaperFleet`: uma conta isolada por estratégia (journal próprio), mesmos candles, janela, universo e premissas de execução e risco; nada seleciona um vencedor |
| `monitor.py` | `build_report` (cobertura, atividade, motivos de abstenção e bloqueio, métricas do Performance Engine sobre a curva de equity e os fills do journal), `evaluate_alerts`/`write_alerts` (JSONL local, sem repetir alerta igual), `divergence` (paper × replay ideal dos mesmos candles) |
| `scripts/soak_paper.py` | soak configurável (duração, intervalo de restart, símbolos); mede RSS, CPU e tamanho do journal, reconcilia após cada restart; nunca roda sozinho |

Regras do relatório: a curva de equity é a do fechamento de cada candle da série de referência,
um passo exato (trecho contínuo mais recente após uma lacuna); `assessment` é só
`no_activity`, `inconclusive` (amostra abaixo dos mínimos) ou `observed`, e **nunca** aprova;
todo relatório carrega a nota de que o resultado é simulado. Estratégias que não passam do
`inconclusive` ou `no_activity` ficam registradas como tal, não ranqueadas.

## Limites

- Só candles: sem book real em tempo real (`report_book` existe e é testado; sem book a
  política padrão abstém). O smoke usa `require_book=False`, política de pesquisa.
- Checkpoint completo por candle: custo cresce com o histórico de ordens e lançamentos;
  medido no smoke, sem extrapolar para operação contínua.
- Funding só entra por evento entregue (`apply_funding`); não há coleta de funding ao vivo.
- Resultado paper não é resultado real; custos e fills seguem o modelo declarado da F5.2.
- Operação contínua exige autorização específica (07.2).
