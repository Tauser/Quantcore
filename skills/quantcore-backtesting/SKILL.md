---
name: quantcore-backtesting
description: Construir e revisar simulação histórica e paper trading do QuantCore.
---

# quantcore-backtesting

Leia docs/BACKTESTING.md e docs/PAPER_TRADING.md. Defina cronologia de disponibilidade, decisão, envio e fill; um candle fechado não permite fill anterior ao fechamento. Execute com modelos explícitos de taxa, spread, slippage, latência e liquidez. OHLCV não prova ordem intrabar nem fila no book; declare hipóteses conservadoras. Verifique ordens não preenchidas, parciais, caixa e posição. Registre dataset/hash, versão da estratégia, parâmetros, seed e custos. Faça validação fora da amostra e walk-forward sem selecionar retrospectivamente o melhor teste. Paper trading requer reconciliação idempotente e recuperação de estado.
