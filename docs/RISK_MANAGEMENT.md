# Gerenciamento de risco

O motor planejado para a Fase 4 avalia sinais sob uma política versionada, com limites configuráveis e motivos verificáveis. Avaliação de risco e execução simulada ficam em fronteiras distintas.

| Controle | Comportamento esperado |
| --- | --- |
| Dados | Bloquear avaliações aprovativas com dados desatualizados ou sem insumos obrigatórios. |
| Dimensionamento | Calcular tamanho a partir do orçamento de risco, referência de entrada e invalidação. Aplicar unidades e arredondamento de forma explícita. |
| Exposição | Aplicar limites por ativo e agregados, incluindo concentração e correlação quando houver dados adequados. |
| Condições adversas | Medir drawdown e volatilidade e aplicar circuit breakers com transições auditáveis. |
| Risco por operação | Registrar perda estimada e relação risco/retorno sob as premissas usadas. |

O resultado registra estado da decisão, versão da política, limites avaliados, exposição observada e códigos de motivo. Testes devem cobrir fronteiras exatas dos limites, entradas ausentes, dado desatualizado, posições existentes, acionamento e recuperação do circuit breaker.
