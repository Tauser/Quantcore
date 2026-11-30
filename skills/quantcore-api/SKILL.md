---
name: quantcore-api
description: Implementar APIs e contratos HTTP versionados no QuantCore.
---

# quantcore-api

Leia docs/DATA_CONTRACTS.md. API injeta dependências; contratos de domínio não importam FastAPI. Versão de rota e schema são explícitas. Só publique endpoints funcionais; health informa apenas a condição que foi realmente verificada. OpenAPI permanece JSON e não há GUI nesta fase. Erros não refletem entradas sensíveis ou exceções internas. Valide JSON de ida e volta, códigos HTTP, campos extras e precisão monetária. Antes de endpoints privados ou exposição externa, implemente autenticação e limites de acesso. Rede externa fica fora de imports e da suíte padrão.
