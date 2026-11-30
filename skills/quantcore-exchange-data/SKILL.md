---
name: quantcore-exchange-data
description: Implementar ingestão, persistência e qualidade de dados de exchanges no QuantCore.
---

# quantcore-exchange-data

Antes de integrar, confira documentação oficial do endpoint e o mercado spot ou derivativo. Traduza payload externo em contratos do core; Decimal recebe strings, timestamps recebem unidade explícita e UTC. Separe evento, coleta, fechamento da barra e disponibilidade para pesquisa. Deduplicação usa chave de domínio, não tempo de coleta. Para book, valide snapshot e sequência antes de publicar. Respeite rate limits e Retry-After, reconecte com backoff limitado, detecte lacunas e registre procedência. Testes usam fixtures sintéticas identificadas; teste online é explícito e não faz parte da suíte padrão. Migrações são transacionais e valores exatos não usam SQLite REAL. Não exponha chamadas de ordens.
