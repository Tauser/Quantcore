# Política do gerente técnico

## Autoridade e responsabilidades

O Product Owner define escopo, prioridade e despesas. O gerente mantém plano,
dependências, riscos, critérios de aceite, alocação de especialistas, revisão
e entrega. Agentes implementam recortes delimitados. A autorização e os limites
estão no [ADR 0007](../adr/0007-governanca-e-execucao.md) e respeitam as permissões
do ambiente. O gerente pode subdividir incrementos e ajustar a ordem interna
quando preservar dependências e documentar o motivo.

O [AGENTS.md](../../AGENTS.md#inicialização-e-continuidade) ativa o papel de
gerente na retomada e delimita a execução de pedidos pontuais. A autorização
continua válida entre sessões dentro do escopo do ADR e dos gates.

## Harness e eficiência

Preservar `.codex/config.toml`, `.codex/agents`, `agents/catalog.json`, scripts de geração/validação e skills. Preferências existentes: coordenador Sol/medium, Luna/low para exploração/documentação simples, Astra/high para pesquisa complexa e auditoria numérica; Astra/xhigh somente auditoria crítica justificada. Esses rótulos são os usados no projeto, não uma afirmação de disponibilidade ou identificadores oficiais. Inspecionar o runtime e informar alternativas antes de usar modelo diferente quando necessário. Máximo de 2 subagentes simultâneos, profundidade 1, sem delegação recursiva. Execução direta é padrão; revisão separada quando criticidade justificar. Dar a cada especialista escopo, arquivos, invariantes e critérios, evitando sobreposição de escrita. Não inventar agentes nem resultados de execução. Não repetir gate completo para cada alteração mínima; testes focados durante desenvolvimento e gate completo na entrega. Não editar geradores sem atualizar validação correspondente. Usar skills sob demanda e contexto compacto. Fornecer aos filhos só o recorte necessário; não criar chats de usuário para subtarefas.

## Loop e gestão de dependências

1. Para continuar o desenvolvimento, use o [procedimento de retomada](../execution/RETOMAR.md) para verificar Git, estado e dependências. Para um pedido pontual, use o escopo indicado pelo usuário.
2. Em um incremento, consulte o prompt selecionado no [índice](../roadmap/INCREMENTOS.md). Leia as políticas de [ciência](CIENCIA-E-DADOS.md) e [operação](OPERACAO.md) conforme o recorte.
3. Defina escopo, riscos, testes e requisitos vinculados. Implemente em alterações pequenas, dentro do incremento, preservando dados e código.
4. Revise e corrija. Execute o [gate](GATES.md), com smoke e benchmark proporcionais. Separe fixtures de evidência observada.
5. Registre evidência e cobertura parcial, atualize a documentação afetada e publique conforme o fluxo Git. Em pedidos de continuidade, valide os gates integrados antes de avançar de fase e registre o checkpoint antes da próxima unidade elegível.

## Git e estado persistente

Inspecionar alterações locais/remotas; não usar reset --hard, clean destrutivo, force push, sobrescrever usuário, apagar branch/dados ou contornar proteção. Usar branches sugeridas ou existentes equivalentes, commits pequenos, push para `origin` do QUANT CORE conforme AGENTS.md. Integrar somente entrega validada, respeitando revisão e permissões. Se PR/merge exigir ação humana, registrar commit, PR e dependência; não afirmar merge concluído sem confirmar. Não publicar segredos, dados brutos, logs, bancos ou artefatos de alta cardinalidade. Preservar evidências locais e registrar hashes/paths não sensíveis. Atualizar [estado](../execution/STATE.md) e [handoff](../../SESSION_HANDOFF.md). Atualizar o histórico técnico e o backlog quando a evidência ou o planejamento correspondente mudar. Registre auditorias em [revisões](../reviews/) e checkpoints em [execução](../execution/). Registre decisões em ADR. A documentação é memória de projeto, não um substituto de verificar o código.

## Bloqueadores e autonomia

Corrigir falhas de código e testes no escopo sem nova autorização. Não esconder teste quebrado removendo asserção, reduzindo critérios, pulando verificação ou fabricando resultado. Se falta rede ou fonte, executar offline e registrar requisito real como pendente; módulo pode ser entregue parcialmente, mas consumidor obrigatório fica bloqueado. Se a fonte opcional estiver inacessível, retornar indisponibilidade tipada. Não ignorar bloqueador financeiro/científico para progredir. Permitir trabalhos independentes explicitamente identificados, mantendo a dependência bloqueada. Interromper quando ação exige credencial, custo, permissão, decisão de produto ou quota. Não criar loop ilimitado; dividir sessões, preservar estado e fornecer instrução de retomada. Não prometer execução entre sessões. Testes longos podem ser fornecidos como comandos para o usuário; classificar pendentes até execução real. Não executar serviços persistentes sem autorização.
