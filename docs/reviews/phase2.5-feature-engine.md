# F2.5 — checkpoint de implementação

Incremento em andamento na branch `codex/quantitative-feature-engine`, a
partir de `0c55d83`. Este documento registra o escopo executado; não é uma
aprovação integral da F2.5 nem do gate integrado da Fase 2.

Há contratos para registro versionado e grafo de dependências, snapshots de
estatísticas e normalizações com corte explícito, cache limitado, persistência
SQLite seletiva e CLI. A agregação OHLCV usa calendários UTC, diferencia
nativo e derivado e rejeita janelas abertas, lacunas e conflitos conhecidos.
O chamador é responsável por entregar todas as revisões relevantes conhecidas
no corte; a declaração de completude não é uma prova independente de origem.

Smoke real offline: `./.venv/Scripts/python.exe scripts/smoke_feature_engine.py`.
Snapshot USD-M BTCUSDT, 40 candles de 1m e oito agregados de 5m em
`[2026-12-03 04:00, 04:40)` UTC, corte 06:43:00.263319 UTC. Foram
conferidos 120 valores contra referência independente. Um microssegundo antes
do commit não havia amostras elegíveis. Arquivo fonte SHA-256
`22a5afbfae765399d40504265548eb045acbf63d08610e844de7f79947504c1c`.
O smoke não valida outras famílias de dados ou mercados.

Um adaptador adicional lê as variantes duráveis de candles USD-M e detecta
conflitos no OHLCV completo, mesmo quando o fechamento coincide. O comando
`./.venv/Scripts/python.exe scripts/smoke_feature_sources.py` repetiu a leitura
do snapshot congelado: zero amostras antes do commit e 40 amostras qualificadas
e 40 variantes no corte. A avaliação causal de indicadores foi testada com
fixtures. Um bundle tipado combina snapshots e indicadores por instrumento e
corte; sua validação não substitui a qualificação da fonte. O adaptador de
indicadores ainda requer revisão completa das barras pelo chamador.
No mesmo snapshot real, `./.venv/Scripts/python.exe scripts/smoke_feature_bundle.py`
conferiu a média e a SMA de cinco candles contra cálculo manual (58.916,88
USDT), compondo ambas no mesmo corte e instrumento. O teste não implica
aprovação dos demais métodos ou fontes.

`./.venv/Scripts/python.exe scripts/smoke_feature_derivatives.py` validou
leituras PIT de OI e funding em cópias dos bancos congelados. Em BTCUSDT e
ETHUSDT, o stream contém por ativo três OI de 5m, três funding aplicados e
59 anúncios; outra amostra contém 288 OI de 5m e um snapshot por ativo. As
dez populações não apresentaram variantes antes do primeiro commit; anúncios
mantêm o horário de aplicação futuro. Hashes e intervalos são emitidos pelo
script. A consulta não demonstra cobertura da fonte upstream.

## Achado causal em revisão

Uma auditoria reproduziu uma corrida no `SQLiteFuturesStore`: o relógio do
certificado é lido após o commit dos dados, mas antes da transação que publica
esse certificado. Uma consulta feita entre esses dois instantes pode retornar
zero variantes; uma consulta posterior com o mesmo corte pode retorná-las.
Portanto o timestamp preservado não prova, sozinho, que o certificado já era
visível a um leitor naquele corte. As contagens anteriores são replays do estado
persistido, não evidência de que um leitor as observou naquele instante.
Até haver testemunho durável de observação ou solução equivalente validada,
o consumo confirmatório PIT histórico por essa via permanece bloqueado.
O achado também afeta as alegações históricas das evidências USD-M de F2.4;
preservam-se os resultados calculados e seus limites, sem afirmar invariância
da leitura no corte sob publicação concorrente.
O envelope de derivativos e o bundle preservam metadados declarados e hashes,
mas não demonstram, por si, a publicação do certificado ou uma visão comum
de todas as fontes. Um recibo posterior não qualifica uma decisão anterior.
Uma solução em desenvolvimento registra uma leitura integral observada sob
barreira e relógio supervisionado; a preservação durável do recibo e sua
vinculação aos resultados ainda precisam ser validadas antes de liberar o PIT.
O protótipo conserva a visão local em SQLite separado, com teste de barreira,
reinício e corrupção. Seu hash não autentica o produtor nem identifica a
instância física. Os limites de incerteza do relógio e a vinculação do recibo
aos cálculos ainda precisam ser incorporados à avaliação confirmatória.

Gate posterior: `./.venv/Scripts/python.exe scripts/check.py` passou com
588 testes, Ruff, mypy, pip check e validação estática do harness. Revisões de
fonte identificaram grade UTC incorreta e conflito anterior a uma lacuna;
ambos receberam correções e testes. Unidades base dos indicadores exigem
metadados tipados de instrumento compatíveis. Este é um gate intermediário.
Uma execução posterior do mesmo gate passou com 628 testes, durante a
integração do bundle de derivativos; não constitui o gate final da F2.5.
O gate subsequente passou com 647 testes, Ruff, mypy, pip check e validação
estática do harness. O recibo foi testado com dados sintéticos; falta
qualificação de relógio real e integração completa ao cálculo.

Gate intermediário `./.venv/Scripts/python.exe scripts/check.py`: 568 testes,
Ruff lint e formato, mypy, pip check e validação estática de 19 perfis e oito
skills. Uma revisão por agente que não implementou o núcleo identificou
lacunas na borda inicial da janela, processamento de commits simultâneos e
ordenação de variantes. As correções têm testes adversariais; a completude do
grupo segue sujeita à origem. Este gate não aprova o incremento completo.

Benchmark sintético `./.venv/Scripts/python.exe tests/benchmark_feature_engine.py`,
Windows 11, Ryzen 9 7900X, Python 3.14.4, uma série, 256 pontos, três
features, 30 execuções com 29 acertos de cache: 247,24 snapshots/s; p50
1,1493 ms, p95 1,333 ms, p99 87,152 ms incluindo primeira execução sem
cache; CPU 0,109375 s; pico Python sem cache 181.611 bytes e pico de working
set do processo 37.462.016 bytes. Amostra pequena, mistura cache/frio e não
representa operação contínua ou concorrente.

Persistem critérios a verificar: integração do executor com todas as famílias
e dependências versionadas, prova de origem e completude PIT junto às fontes,
smokes proporcionais às fontes elegíveis, benchmark multidimensional, relatório
integrado da Fase 2 e gate final. Candles Spot seguem sujeitos à restrição
documentada na F1.6; liquidações continuam amostrais. Não avançar para F3
com base neste checkpoint.
