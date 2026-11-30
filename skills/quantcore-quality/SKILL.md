---
name: quantcore-quality
description: Executar testes, revisão de qualidade, desempenho e observabilidade do QuantCore.
---

# quantcore-quality

Use Python 3.14 no venv local e scripts/check.py. Prefira testes de invariantes e erros relevantes a cópias da implementação. Fixtures sintéticas ficam em tests e são identificadas. Registre saída e código de retorno; testes ASGI não provam conectividade com exchanges. Performance exige workload, hardware, percentis, consumo e repetibilidade; otimize apenas gargalos medidos. Logs JSON usam UTC e campos permitidos, sem segredos ou payloads brutos. Recuperação, concorrência e carga entram quando existir serviço correspondente; não simule resultados. Não altere arquivos de outro agente sem coordenação.
