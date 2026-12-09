# Checkpoint 08.4 — AI Intelligence

Estado: `implemented` (sem commit). Referência: [AI.md](../AI.md).

## Entrega
`quantcore.ai`: evidências citáveis, prompt com dados delimitados e redação de segredos,
contrato de provedor com modo offline, validador, relatório determinístico PT/EN e avaliação do
validador. Nenhuma autoridade financeira: sem import de execução, risco (engine), rede ou paper.

## Evidências
- 17 testes sintéticos: números não declarados recusados na origem, id estável, corte; relatório
  determinístico válido por construção; cada violação nomeada (citação ausente, referência
  inexistente, número falso, excesso de certeza, probabilidade, previsão, causalidade, instrução de
  trade, ausência omitida ou inventada); schema inválido; timeout, falha e resposta grande;
  injeção no texto externo omitida; segredos redigidos; resposta que obedece injeção cai no fallback;
  logs sem conteúdo; varredura de imports.
- Smoke offline com dados reais dos stores locais (macro e notícias): 8 evidências, ausências
  declaradas (consenso, book), fallback produzido; uma resposta fraudulenta de provedor roteirizado
  rejeitada pelo validador. Nenhum modelo chamado, nenhum custo.

## Revisão independente (subagente, sem revisor humano)
3 bloqueantes corrigidos com teste: o título de seção não era validado (ordem, probabilidade e número
passavam por ele), números contrabandeados (`4.1e5`, `100k`, `9999` após uma data, `v99999`) e um
provedor que devolve não-texto ou levanta `SystemExit` quebrava o fallback. Corrigidos também:
léxico de proibições ampliado e normalizado (NFKC, caixa, espaços), redação de mais formatos de
segredo, texto livre do pack (ausências, versões, qualidade) exigido em texto simples e sanitizado no
prompt. O validador é best effort: uma paráfrase pode escapar; a defesa estrutural é a saída ser texto
não vinculante, sem caminho para execução ou risco.

## Pendências
Sem provedor real (exige autorização); sem avaliação de qualidade de modelo; números por extenso não
conferidos.
