# Checkpoint 08.3 — Notícias e eventos institucionais

Estado: `implemented` (sem commit). Referência: [NEWS.md](../NEWS.md).

## Entrega
`quantcore.news`: fontes qualificadas por leitura, parsers seguros, tratamento de conteúdo externo,
deduplicação com versões e correções, classificação e verificação por fontes independentes, sentimento
como estimativa não avaliada, fluxos não qualificados e eventos para o EH-06.

## Evidências
- 14 testes sintéticos: limpeza e sinalização de injeção, RSS com fuso/limite/itens vazios, DTD e
  entidades recusados, GDELT só metadados, fetch com teto de tamanho e https, URL canônica e
  clusters, fontes contraditórias mantidas e marcadas, versões e correções com leitura as-of, taxonomia
  ordinal, `verified_news` só com fontes independentes, sentimento com avaliação, fluxos, eventos.
- Smoke real (2026-12-09): SEC, Federal Reserve e BCE qualificados (60 itens, nenhum sem horário,
  nenhum sinalizado como instrução, trecho máximo 255 caracteres); 59 clusters, 30 eventos EH-06
  (regulação 25, institucional 4, macro 2, insolvência 1); todos `primary_statement`. GDELT
  respondeu 429 duas vezes: `unqualified`, nenhuma notícia de agregador foi lida.

## Revisão independente (subagente, sem revisor humano)
4 bloqueantes corrigidos com teste: DTD/entidade em feed UTF-16 passava (agora o expat recusa em
qualquer codificação), link Atom errado (`replies` no lugar de `alternate`), dedup que fundia
manchetes diferentes e não disputava alegações opostas, e o `seendate` do GDELT tratado como
publicação (agora `first_seen_at`, `published_at` fica vazio). Corrigidos também: redirects
seguidos à mão (https, mesmo host, sem IP privado), injeção checada após normalização (tags,
zero-width, NFKC, PT) e dedup comparando com todos os membros.

## Pendências
GDELT intermitente; sem fornecedor licenciado; sem teste de verified_news em dado real (só fontes
primárias lidas); classificação por palavras-chave.
