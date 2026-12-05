# F3.1 — checkpoint de implementação

Incremento em andamento na `main`, a partir de `4fede53`. Este documento registra o primeiro recorte; não é a aprovação
da F3.1 nem do gate integrado da Fase 3.

## Escopo entregue

Pacote `quantcore.intelligence`, sem dependência de API, rede ou adaptadores.

- **Contrato de evidência** (`evidence.py`). `MarketEvidence` registra família,
  método e versão, instrumento, mercado, horizonte, corte, disponibilidade,
  validade (`valid_until`), entradas com janela e contagem, parâmetros,
  qualidade, estado, força e margem até o limiar, medições, contradições,
  natureza (`inferred` por padrão), referências e explicação. Evidência
  válida exige estado nomeado, entradas visíveis no corte e validade futura.
  Abstenção (`warm_up`, `insufficient`, `gap`, `stale`, `unavailable`,
  `domain`) tem estado `unknown`, sem força nem validade. Força e margem são
  índices das regras, não probabilidades. `fingerprint()` verifica replay.
- **Segmento visível** (`segment.py`). Só entram barras com
  `available_at <= as_of`; uma barra fechada e ainda não publicada é
  conhecimento ausente. Usa-se apenas a sequência contígua final; lacunas e
  dados vencidos levam à abstenção. Ordem, cadência e fechamento após o corte
  são erro do chamador.
- **Tendência** `trend-adx-efficiency` v1: ADX(14), DI e efficiency ratio de
  Kaufman(20). Tendência exige ADX ≥ 25, ER ≥ 0,30 e DI coerente com a
  variação líquida; range exige ADX ≤ 20 e ER ≤ 0,15; o resto é `transition`.
  Conflitos entre ADX e ER e entre DI e variação líquida ficam explícitos.
- **Momentum** `momentum-rsi-roc` v1: RSI(14) com faixa 45/55 confirmado pelo
  sinal do ROC(12); divergência entre eles vira `transition` com contradição.
- **Volatilidade** `volatility-atr-rank` v1: posto médio do ATR%(14) atual
  entre os 100 valores anteriores (mínimo 30), sem incluir o próprio valor
  nem dados futuros. Baixa ≤ 0,20 e alta ≥ 0,80.
- **Níveis, rompimento e divergência** (`regime_levels.py`). Pivô com
  `span` 3 só existe depois que a barra `i + span` está disponível; o atraso
  de confirmação é publicado como medição. Suporte e resistência vêm dos cinco
  pivôs confirmados mais recentes. Rompimento, reteste e falha usam o último
  pivô confirmado e tolerância relativa de 0,1%. Divergência compara os dois
  últimos pivôs confirmados com o RSI nesses pontos.
- **Multi-timeframe** `trend-multi-timeframe` v1: alinhamento exige todos os
  horizontes válidos e não vencidos; caso contrário abstém. Discordância entre
  horizontes e contradições dos componentes ficam visíveis. É evidência
  derivada dos componentes e não deve ser contada junto com eles.
- **Sensibilidade** (`sensitivity.py`): reclassifica com um parâmetro alterado
  por vez e registra estabilidade; configurações inválidas ficam como `None`.

Os limiares são padrões de desenvolvimento fixados antes de qualquer avaliação
e não foram ajustados a resultados. Correlação, rotação de capital e dominância
**não** foram implementadas: não há fonte e universo elegíveis, então ficam
bloqueadas conforme o prompt. Nenhum classificador emite estratégia ou ordem.

## Validação

Testes sintéticos em `tests/test_intelligence_regimes.py` (19, marcados
`synthetic`): contrato, visibilidade, lacuna, dado vencido, abstenção por
domínio, sequências controladas de alta, baixa e range, conflitos explícitos,
ausência de look-ahead com barra publicada depois do corte, replay por
fingerprint, volatilidade sem valores futuros, atraso de confirmação de pivô,
rompimento, reteste e falha, divergência baixista que só aparece após a
confirmação, multi-timeframe alinhado, misto e vencido, e sensibilidade.

Gate provisório em Linux com Python 3.14.6 e o lock do projeto: Ruff lint e
formato ok, 751 testes ok, pip check ok. O mypy acusou os mesmos três erros de
`type: ignore` específicos de plataforma que já aparecem na `main` fora do
Windows; o pacote novo passou no mypy estrito. **O gate oficial no Windows
ainda não foi executado**, então o incremento não está `verified`.

Gate oficial no Windows em 2026-12-05, Python 3.14.4, `scripts/check.py`:
validação estática ok, Ruff lint ok, Ruff format ok (350 arquivos), mypy sem
erros em 92 arquivos, pytest com 791 testes ok e pip check ok. Os 791 incluem
40 testes de `tests/test_utc_timestamp.py` e `tests/test_utc_window.py`, não
rastreados e fora deste incremento; sem eles, 751 testes ok. Ruff e mypy
também viram esses arquivos não rastreados. O smoke reproduziu a tabela abaixo
no mesmo dia. A F3.1 continua `in_progress` até a revisão independente.

Smoke real de pesquisa: `./.venv/Scripts/python.exe scripts/smoke_regimes.py`
sobre cópia de `data/market-soak.sqlite3` (SHA-256 `e166db12b1d57eb90230e0ebb4026c5c83d88b947494d61444c2be49b5c8e42d`),
Spot BTC/USDT e ETH/USDT, 63 candles finais de 1m e 3.629 de 1s por ativo,
corte 2026-11-30 10:08:01 UTC. Candles Spot seguem bloqueados para consumo
confirmatório (gate 1.6). Resultados no corte:

| Família | BTC/USDT | ETH/USDT |
| --- | --- | --- |
| Tendência 1m | transition (ADX 21,2; ER 0,141) | transition, contradição ADX × ER (ADX 35,1; ER 0,001) |
| Momentum | positive (RSI 65,7) | positive (RSI 57,3) |
| Volatilidade | low (posto 0,104 em 48) | normal (posto 0,375 em 48) |
| Níveis | between_levels | between_levels |
| Rompimento | no_breakout | no_breakout |
| Divergência | none | none |
| Multi-timeframe 1s/1m | mixed | mixed |

O replay repetido gerou fingerprints idênticos, o ER conferiu com referência
independente em ponto flutuante e a varredura causal barra a barra teve 27
abstenções de aquecimento em ambos. A estabilidade da tendência sob oito
perturbações de limiar foi 0,857 (BTC) e 1 (ETH). A amostra é curta e não diz
nada sobre capacidade preditiva.

## Pendências

- Revisão independente (não houve revisão separada).
- Smoke USD-M (somente `research_only`, ADR 0008) e amostra mais longa.
- Referência independente para ADX e RSI dentro do smoke (hoje herdada da F2.2).
- Correlação, rotação e dominância bloqueadas até fonte e universo elegíveis.
- Persistência das evidências fica para o primeiro consumidor (ADR 0002).
