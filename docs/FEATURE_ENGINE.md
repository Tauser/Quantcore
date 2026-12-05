# Features e janelas temporais

O motor da F2.5 está em construção. O catálogo pode ser inspecionado com
`python -m quantcore.quantitative.feature_cli catalog`, e a definição de uma
estatística ou normalização com `python -m quantcore.quantitative.feature_cli
definition mean`. Para qualquer uma das cinco famílias, use o ID qualificado
e a versão exata, como em `definition indicators.sma --version 1`. O cálculo de `snapshot`, armazenamento seletivo, `get`,
`page`, `diagnostic` e `reproduce` usam a mesma CLI; consulte `--help`.

`FeatureEngine.snapshot` aceita uma série, uma cadência e métricas unárias
por requisição. O corte precisa conter o conjunto completo das revisões
duráveis pertinentes, inclusive o antecedente da janela quando existente.
`complete_revision_set=True` é uma declaração do chamador e não comprova a
completude por si só. Não use a API como atalho para liberar dados Spot cujo
consumo confirmatório continua bloqueado pela F1.6.

`IncrementalFeatureEngine` admite grupos completos de observações e fecha o
corte: variantes do mesmo grupo devem entrar juntas. Consultas posteriores
no mesmo corte podem avançar o fim da janela sem novos dados. Para retornar a
janelas anteriores, utilize lote ou uma nova instância. Valores indisponíveis,
conflitos e lacunas permanecem explicitados na qualidade, não são preenchidos.

`aggregate_candles` exige uma série de candles já identificada e qualificada;
suas janelas são UTC, com semana iniciada na segunda-feira e mês de calendário.
A agregação não comprova que o chamador forneceu todas as revisões. Nenhum
valor é emitido para janela aberta, lacuna ou conflito. As cinco normalizações
operam somente na janela passada, incluindo o ponto atual, e retornam erro de
domínio quando a escala necessária é zero.

O catálogo mantém os metadados disponíveis das cinco famílias, identificados
por origem e versão. O DAG de estatísticas e normalizações calcula uma vez
cada nó selecionado ou necessário. Z-score normalizado usa a estatística
z-score. As outras normalizações reutilizam da média a qualidade, a janela
e as referências, aplicando sua fórmula aos valores da mesma janela.
`evaluate_indicators_as_of` aceita um mapeamento ordenado de pares
(ID qualificado, versão) para parâmetros e resolve as revisões das barras
uma vez por chamada. `WitnessedDerivative.calculate` admite a chave
versionada de OI ou funding e verifica a população do recibo.
`evaluate_trade_features_as_of` calcula fluxo de trades, delta de volume
cumulativo e perfil de volume a partir de uma seleção compartilhada. Os
resultados preservam a revisão, a cobertura observada e os conflitos no corte.
As dependências desconhecidas de outros métodos continuam explícitas no
[catálogo e checkpoint](reviews/phase2.5-feature-engine.md).

`read_futures_close_series(purpose="research", ...)` carrega em memória as
variantes armazenadas de candles finais USD-M para instrumento, intervalo e
corte declarado. O retorno tem elegibilidade `research_only` e sinaliza
alterações conflitantes no candle mesmo que o fechamento seja igual.
`evaluate_indicator_as_of` avalia indicadores sobre barras fornecidas pelo
chamador, que é responsável por sua identidade e pelas revisões completas;
cada chamada refaz o segmento, incluindo os dados necessários à inicialização.
Para resultados em unidade base, forneça `base_unit` e metadados tipados do
instrumento compatíveis com venue, mercado, símbolo e unidade da série.
Os adaptadores `read_open_interest_series` e `read_funding_series` também
exigem `purpose="research"`. Variantes conflitantes impedem o cálculo da
população. Os três adaptadores retornam `FuturesUTCVisibilityError` para
pedidos confirmatórios, inclusive quando o propósito é omitido.

`FeatureBundle` reúne snapshots de métricas e resultados de indicadores para
um mesmo instrumento e corte, preservando timeframes e referências. A
identidade depende do conteúdo e independe da ordem das entradas. A cadência
de indicadores informada no bundle é responsabilidade de quem os produz.

### Reprodução de derivativos com recibo

Use `observe_futures_series(..., capture_barrier=True)` para registrar, no recibo
v2, a leitura após materializar as linhas e a leitura após validar suas variantes.
Ambas ocorrem sob a mesma transação SQLite com exclusão de escritores. A opção
padrão mantém o formato v1. Os ticks monotônicos só são comparáveis na captura.

`WitnessedDerivative.bundle_entry()` inclui o SHA-256 do recibo e a elegibilidade
`research_only` na identidade do bundle. Após carregar o bundle persistido, use
`WitnessedDerivative.reproduce_entry(entry, receipt_store)` para recuperar o
recibo e conferir o cálculo. A validação estrutural isolada de um bundle aceita
referências sem consultar o banco de recibos.

### Book e trades no mesmo corte

`evaluate_book_features_as_of` recebe chaves (ID, versão) e uma visão do book
reconstruída por `replay_book_depth`. A análise de profundidade usa a visão
mais recente. A variação do book exige seu predecessor imediato na mesma
geração e faixa de preços. As duas visões precisam estar sincronizadas,
dentro da idade máxima e com recibos disponíveis no corte.

Para `orderflow.compare_observed_flow`, forneça também as observações
de trades e o feed. O executor considera o tempo de execução dos trades no
intervalo entre as duas recepções de book, incluindo a primeira e excluindo
a última. O resultado conserva o desequilíbrio de fluxo do book (OFI),
o delta dos negócios, a revisão e a cobertura. Uma população observada
vazia produz delta ausente. A comparação é descritiva.

`WitnessedRatio` e `WitnessedLiquidations` recalculam as populações a partir
de um recibo persistido. O resultado é elegível para pesquisa. A cobertura das
liquidações é amostral e uma janela vazia mantém valores ausentes.

Os resultados de `WitnessedRatio` e `WitnessedLiquidations` podem ser
incluídos em bundles com `bundle_entry()` e revalidados a partir do banco
de recibos por `reproduce_entry()`. A referência e a elegibilidade de
pesquisa acompanham a entrada.
