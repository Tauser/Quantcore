# Segurança

## Fundação

- Configurar segredos fora do código e usar somente valores não sensíveis nos exemplos. Logs podem registrar códigos de erro e metadados operacionais permitidos, resguardando segredos, configurações completas e bodies externos.
- Validar entradas na fronteira e manter erros previsíveis e mensagens públicas sem detalhes internos. A API mínima expõe liveness e OpenAPI JSON. O escopo atual é uso local.
- Separar configuração e composição HTTP do domínio. Preservar revisão independente para alterações críticas e registrar os limites da validação.

## Fases futuras

- Na ingestão, priorizar dados públicos, validar esquemas, limitar tempo e tamanho de requisições e disciplinar tentativas de recuperação conforme regras da fonte.
- Para APIs de dados, definir autenticação, autorização, escopos, paginação, tratamento de erros e política de acesso a streams. Na Fase 9, exercitar acesso permitido e negado, indisponibilidade e recuperação.
- Na inteligência artificial, tratar notícias e conteúdo externo como dados não confiáveis. Relatórios devem apontar referências, preservar contradições e expor ausência de evidência. Testar entradas externas que tentem alterar a tarefa ou introduzir preços, métricas e resultados sem fonte.
