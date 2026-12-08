# Simulador de execução, custos e carteira histórica (F5.2)

Pacote `quantcore.execution`. Ordens simuladas são hipóteses sobre o que uma venue
faria, nunca instruções a uma venue. Nenhum módulo importa API, adaptador ou cliente de
rede, e nada aqui cria, roteia ou executa uma ordem real.

## Módulos

| Módulo | Conteúdo |
| --- | --- |
| `model.py` | `ExecutionModel` v1 versionado (latência, taxas maker/taker, meio spread, slippage, impacto, participação, penetração do limit, política intrabar, margem) e as hipóteses de cada tipo de ordem |
| `orders.py` | `Order` (market, limit, stop; reduce-only, OCO, pai/filho), `OrderEvent`, `OrderReport`, `Fill`; status e motivos de vocabulário fechado |
| `ledger.py` | `Ledger` idempotente: caixa, posição líquida, custo médio, PnL realizado e não realizado, taxas, funding, margem, liquidação modelada, `portfolio()` para o Risk Engine e `reconcile()` |
| `simulator.py` | `ExecutionSimulator`: avança uma vela por vez, em ordem de disponibilidade |
| `links.py` | `bracket_from_decision` (entrada, stop e alvo a partir de uma `RiskDecision`), `BarFeed` (entrega ao simulador cada vela que o replay tornou conhecida) e `run_sensitivity` |

## Regras causais

- Uma ordem fica ativa `latency` depois da submissão. Só uma vela que **começa** em ou
  depois desse instante pode preenchê-la. A vela que cruza a ativação é ignorada, porque
  o caminho de preço dentro dela é desconhecido. Com velas de 5 min e decisão tomada na
  disponibilidade de uma vela, o primeiro fill possível é a abertura da vela seguinte à
  que já começou: é um custo de tempo conservador, não um bug.
- O cancelamento também tem latência. Uma vela que abre antes de ele valer ainda pode
  preencher a ordem (a corrida do cancelamento pode ser perdida).
- Ordens filhas ficam `pending` até o pai preencher e morrem com ele. Se uma filha
  preenche, o resto do pai é retirado (`protective_exit`).
- O relógio do simulador nunca anda para trás; as velas de uma série entram em ordem
  crescente; um book só vale se estava disponível na abertura da vela.
- Fills são datados no fim da vela (o instante dentro dela é desconhecido) e só ficam
  conhecidos na disponibilidade da vela. Uma posição aberta numa vela não paga o funding
  de um instante dentro da mesma vela.

## Liquidez, fila e custos

- Book visível não garante fill: ele só limita o tamanho (`max_book_share`) e alarga o
  spread. O tamanho de um fill é limitado por uma fração do volume da vela
  (`max_participation`), **compartilhada** por todas as ordens da vela, e o resto
  continua aberto.
- Limit: nunca melhor que o seu preço. A posição na fila é desconhecida, então tocar não
  é preencher: o preço precisa negociar além do limit por `limit_penetration_rate`
  (obrigatoriamente positivo). Toques sem fill são contados em `queue_blocked_bars`. Um
  limit já executável na abertura preenche como taker no próprio preço.
- Stop (stop-market): dispara quando a faixa da vela alcança o preço e preenche no stop ou
  na abertura, se a vela abre além dele (gap), mais custos. O restante vira market.
- Market: abertura da primeira vela elegível, mais meio spread (ou metade do spread do
  book visível, se maior), slippage e `impacto × participação`. O preço arredonda contra
  o operador ao tick. Tipos de ordem fora de `enabled_types` são recusados.
- Taxas maker/taker, caixa e margem limitam o tamanho; ordens reduce-only nunca abrem
  nem invertem posição.

## Candle ambíguo

A política padrão é `adverse`: stops de proteção antes de market, entradas e alvos; um
stop filho pode disparar na vela em que o pai preencheu, um alvo filho nunca; com stop e
alvo tocados na mesma vela, vale o stop. A política `favorable` existe só como o outro
limite de uma análise de sensibilidade (`run_sensitivity`, que exige uma variante
conservadora), vai marcada em cada fill e é `conservative=False` no modelo. O spread da
sensibilidade é a incerteza declarada do candle, e vale zero se nenhuma vela da amostra
foi ambígua.

## Ledger

- Instrumentos `asset` pagam e recebem o notional em caixa e não podem ficar short nem
  deixar o caixa negativo; instrumentos `margin` movem só PnL realizado, taxas e funding
  pelo caixa e valem `qtd × (mark − entrada)`, a mesma convenção do Risk Engine.
- Custo médio arredondado a 1e-12; virada de posição abre a nova posição ao preço do fill.
- Cada lançamento tem id: o mesmo lançamento repetido é inócuo; o mesmo id com outro
  conteúdo, ou um lançamento fora de ordem temporal, é erro.
- Funding: pagamento `−posição × mark × taxa` (taxa positiva: long paga), só sobre a
  posição aberta estritamente antes do instante; só instrumentos `margin`.
- Margem e liquidação seguem o modelo declarado (`initial_margin_rate`,
  `maintenance_margin_rate`, `liquidation_fee_rate`), não o procedimento de uma exchange.
- `reconcile()` refaz o diário num ledger novo e confere caixa, posições, PnL realizado,
  taxas e funding.

## Integração com o risco

Salvo desligamento explícito, uma ordem que abre ou aumenta exposição precisa citar uma
`RiskDecision` `approve`/`reduce` registrada (`register_approval`), do mesmo instrumento e
lado, e a soma das ordens não passa da quantidade aprovada. `ledger.portfolio()` devolve
a carteira que o Risk Engine lê na decisão seguinte, com a marca d'água que nunca cai.

## Limites conhecidos

- Premissas de tick, lote, taxas e meio spread são declaradas, não lidas da venue.
- Só candles; trades, book, OI e funding reais não alimentam o simulador (o funding é um
  evento que o chamador fornece).
- A política padrão de risco orça custos menores que os do simulador, então uma perda
  pode passar do orçamento por gap e custos; o smoke conta esses casos.
- Preço dentro da vela é desconhecido: toda a incerteza intrabar está na política, não
  em dados.
