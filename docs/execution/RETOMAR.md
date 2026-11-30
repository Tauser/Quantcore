# Retomar o QuantCore

O protocolo obrigatório começa no [AGENTS.md](../../AGENTS.md#inicialização-e-continuidade).
A autorização registrada no [ADR 0007](../adr/0007-governanca-e-execucao.md)
permite retomar as fases 2 a 9 em outra sessão. Um pedido pontual fica restrito ao
trabalho solicitado, inclusive quando a sessão anterior deixou um incremento elegível.
Se o usuário indicar uma tarefa específica junto de um verbo de continuidade,
o recorte explícito determina o trabalho.

1. Leia [SESSION_HANDOFF.md](../../SESSION_HANDOFF.md) e [STATE.md](STATE.md).
   Confirme raiz, branch e alterações com `git rev-parse --show-toplevel`,
   `git status --short --branch` e `git diff`. Consulte commits e confirme o
   remoto com `git log`, `git remote -v` e, quando relevante,
   `git ls-remote origin` para as referências envolvidas. Use referências
   locais como cache se o remoto estiver inacessível e registre essa limitação.
2. Cruze o último gate aprovado com sua auditoria e a branch ou commit que
   contém a entrega. Se o handoff estiver desatualizado, reconcilie-o com a
   evidência e o Git. Diferencie verificação da entrega e integração à `main`.
3. No [índice](../roadmap/INCREMENTOS.md), escolha o primeiro incremento
   autorizado com dependências satisfeitas. Leia apenas seu prompt e os
   [gates](../governance/GATES.md), contratos, políticas, ADRs e skills
   necessários. Confira os critérios de aceite, o primeiro critério
   pendente e bloqueios aplicáveis antes de alterar o código.
4. Siga o [loop do gerente](../governance/GERENCIA.md#loop-e-gestão-de-dependências).
   Preserve alterações e dados locais. Atualize o estado e o handoff com
   gate, evidências, branch/commit, bloqueios e próxima ação após cada entrega.
