# Inteligência macro global — dados, vintages e leitura point-in-time (F8.1)

Pacote `quantcore.macro`. Fonte única nesta fase: FRED/ALFRED (St. Louis Fed), com chave
gratuita em `QUANTCORE_FRED_API_KEY` (variável de ambiente ou `.env`, ignorado pelo Git; a chave
nunca vai a log, repr, exceção ou arquivo versionado). Uso pessoal e não comercial; nada é
redistribuído. As séries ficam num SQLite local (`data/macro`, ignorado pelo Git), decisão do
Product Owner em 2026-12-09; a regra de não armazenar dados de mercado não vale para elas.

| Módulo | Conteúdo |
| --- | --- |
| `catalog.py` | 14 datasets declarados: fonte, papel (`primary`/`proxy`, com o que o proxy representa), unidade, frequência, licença |
| `fred.py` | cliente somente leitura: metadados, observações com todas as vintages, datas de release; espaçamento, retry, erros sem a requisição |
| `store.py` | SQLite idempotente: mesma (série, período, vintage) com outro valor é erro; coleta datada |
| `qualify.py` | qualifica cada dataset contra a fonte (título, frequência, dados, vintages) |
| `pit.py` | `as_of`, `initial_releases`, `changes`, `surprise`, `release_events`, `association`, `macro_events` |

## Regras

- Três instantes separados: **período**, **vintage** (`realtime_start`) e **coleta**. A fonte dá
  datas, não horas: um valor é usável a partir das 00:00 UTC do dia **seguinte** à vintage
  (premissa conservadora declarada, não medida).
- Séries diárias que a ALFRED não serve com histórico completo de vintages (`revises=False`:
  DFF, DGS10, DGS2, VIX, S&P 500, Nasdaq Composite) entram com disponibilidade **assumida**
  (período + 1 dia), marcada em `reasons`; nunca se apresenta isso como vintage.
- Valor ausente (`.`) é ausente; nada é preenchido. Revisão é invisível antes da sua vintage.
- **Surpresa** só existe com consenso conhecido *antes* do release e para o valor inicial; sem
  fonte de consenso, é `unavailable` com motivo. `changes` são diferenças descritivas do que era
  conhecido, não surpresas.
- Calendário de releases (`release/dates`): datas previstas e ocorridas; uma data listada depois
  de passar é `retrospective`. O histórico coletado hoje é todo retrospectivo.
- Proxies: DXY → índice amplo do dólar (cesta diferente); liquidez global → balanço do Fed e M2
  dos EUA (um banco central/uma moeda); Nasdaq → Composite, não o Nasdaq-100.
- `association` correlaciona a mudança de cada release com o retorno do mercado depois dela;
  leva n, rótulo de amostra pequena e a nota "não é causalidade". Mercado fechado: a janela se
  estende ao próximo fechamento, sem preço inventado.
- `macro_events` entrega os releases iniciais como eventos (instante = primeiro uso possível)
  para o EH-04; nenhuma hipótese causal é registrada.

## Limites

- Ouro (LBMA PM na FRED) não está mais disponível: `unavailable`, sem substituto.
- Sem consenso de mercado: nenhuma métrica de surpresa real até haver fonte com data de
  conhecimento demonstrável.
- Fontes além da FRED (BLS direto, releases oficiais, índices com direitos verificados) ficam
  para depois; S&P 500, VIX e Nasdaq na FRED têm restrições do licenciante.
- Só EUA; liquidez global é proxy.
