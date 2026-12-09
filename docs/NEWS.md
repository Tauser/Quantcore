# Notícias, regulação e eventos institucionais (F8.3)

Pacote `quantcore.news`. Conteúdo externo é **dado**, nunca instrução. Os itens ficam num SQLite
local (`data/news`, ignorado pelo Git), só com trecho curto limitado pela licença de cada fonte.

| Módulo | Conteúdo |
| --- | --- |
| `catalog.py` | fontes declaradas: SEC, Federal Reserve, BCE (primárias) e GDELT (agregador, só metadados); licença, limite de reprodução e atribuição por fonte |
| `sources.py` | RSS/Atom e GDELT DOC: tamanho máximo, XML sem DTD/entidades, https apenas; fuso desconhecido fica desconhecido |
| `safety.py` | limpeza (sem marcação nem caracteres de controle), corte no limite da fonte, sinalização de texto com cara de instrução |
| `dedup.py` | URL canônica, versões e correções, clusters de republicação (original = mais antigo), disputa entre fontes |
| `classify.py` | taxonomia versionada (regulação, geopolítica, macro, insolvência, falha de exchange/protocolo, institucional, token unlock), relevância ordinal, confiança pelo tipo de fonte, `verify` |
| `sentiment.py` | léxico `lexicon-1`: estimativa com versão e avaliação (`not_evaluated` até haver conjunto rotulado) |
| `flows.py` | fluxos de ETF, stablecoins, institucionais e reservas: todos `not_qualified` |
| `events.py` | eventos para o EH-06, no instante de disponibilidade; sem causalidade |
| `store.py`, `qualify.py` | versões e leitura as-of; qualificação por leitura da fonte |

## Regras

- **Quatro tempos**: publicação e atualização (alegadas, podem faltar: nunca inventadas), coleta e
  disponibilidade (= coleta). Um item só existe para o sistema a partir da sua disponibilidade; uma
  correção coletada depois não reescreve o que se sabia antes (`store.as_of`).
- **Tipos de evidência**: `primary_statement` (a própria parte fala), `unconfirmed_claim`
  (agregador/RSS), `verified_news` só quando fontes *independentes* (origem e domínio diferentes)
  concordam e o cluster não é disputado, `interpretation` (veículo de opinião). Republicação da
  mesma agência não soma confirmação.
- **Conteúdo protegido**: só título, URL e trecho até o limite da fonte (GDELT: zero, só
  metadados). Atribuição registrada por fonte.
- **Prompt injection**: o texto é limpo e cortado; frases como "ignore previous instructions" marcam
  `injection_flag` (um sinal para humano, não um filtro que torne o texto seguro de obedecer). Nada no
  texto é executado, seguido ou buscado.
- **Sentimento** é estimativa de linguagem, não fato nem sinal de mercado.
- **Fluxos** (ETF, stablecoin, institucional, reservas de exchange) exigem fonte com unidade e
  metodologia; variação de supply de stablecoin não é fluxo para exchange.

## Limites

- Só RSS oficiais e GDELT; fornecedores licenciados não foram contratados. GDELT respondeu 429
  no smoke (limite de taxa): ficou `unqualified` naquele momento, sem substituto.
- Classificação por palavras-chave (PT/EN), sem entidade nem idioma automáticos além da lista.
- Dedup por título/URL: reescritas profundas do mesmo fato podem escapar.
