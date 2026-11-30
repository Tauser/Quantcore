# ADR 0007 — Governança e execução sequencial

Aceito em 2026-11-30 (America/Sao_Paulo).

## Contexto

O repositório já continha especificações, perfis, documentação operacional e
evidências. O pacote de transição acrescentou políticas, gates, planejamento por
incremento e modelos. A regra anterior exigia autorização a cada novo escopo.

## Decisão

O Product Owner autorizou explicitamente as fases 2 a 9 em sequência no pedido
de integração da gerência de 2026-11-30. O gerente planeja, implementa,
delega quando justificado, revisa, valida, documenta, faz commits e publica
incrementos elegíveis no `origin`. A progressão depende dos gates e das
dependências. O gate 1.6 audita a transição sem reconstruir F0–F1.

O escopo é backend headless e simulação. Despesas, credenciais, exposição
pública, produção externa, alteração fundamental de produto e permissões
adicionais exigem autorização específica. F10, GUI, hardware e negociação real
ficam fora desta autorização.

## Alternativas e consequências

Manter o pacote em paralelo duplicaria o estado e as regras. Incorporar todas as
instruções em AGENTS.md aumentaria a leitura inicial. A estrutura escolhida
adota [fontes oficiais por categoria](../governance/README.md) e leitura sob
demanda. O gerente registra estado, evidência e bloqueios a cada checkpoint.
Os perfis, skills e ferramentas de validação permanecem na estrutura existente.
