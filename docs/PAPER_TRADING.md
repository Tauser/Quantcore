# Paper trading

A Fase 7 prevê execução simulada com dados reais, carteiras virtuais e políticas de risco e preenchimento versionadas. Ordens, posições e lançamentos pertencem ao simulador. Avaliar taxas, slippage, disponibilidade e liquidez das observações. Registrar decisões, estados de ordem e preenchimentos parciais quando aplicáveis.

## Estado e recuperação

Persistir decisões, eventos e saldos com chaves idempotentes. Reconstruir posições, caixa, PnL realizado e PnL não realizado com referências explícitas às marcas de mercado. Reconciliação compara estado materializado com lançamentos e registra divergências. Recuperação usa o último estado consistente e evita contabilizar novamente um evento processado.

O aceite exige cenários de preenchimento, ordens sem execução, reentrega e reinício em transições críticas. Comparações entre estratégias identificam janela, universo, política de execução, dados usados e métricas, com as diferenças de configuração necessárias para interpretar o resultado.
