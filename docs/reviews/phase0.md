# Revisão independente — Fase 0

Data: 2026-11-29. Revisor nativo: independent_review. Modelo solicitado:
gpt-6.2-astra/xhigh; modelo efetivo não observável independentemente.
Implementador: backend_foundation (gpt-6.2-sol/high); scripts e integração: coordenador.

## Achados e resolução

| Prioridade | Achado | Resolução verificada |
|---|---|---|
| P1 | Candle final coletado antes do fim ou parcial antes da abertura aceito | Invariantes temporais adicionadas; parcial atrasada continua válida |
| P2 | Decimal finito fora da faixa float recusado; texto com underscore aceito | Gramática ASCII, finitude e comparação exatas; ida e volta JSON testada |
| P2 | `60s` e `1m` geravam duas chaves para a mesma janela | Canonicalização pela maior unidade exata antes de compor a chave |
| P2 | Comando Uvicorn podia registrar query strings no access log | README usa --no-access-log; smoke usa access_log=False |
| P2 | Catálogo vazio passava no gate e nomes sem validação podiam escapar do diretório | Validação integral antes da geração, 19 funções, nomes ASCII únicos e conjunto de TOMLs exato |

O revisor repetiu provas JSON de cronologia, offsets UTC, finitude, gramática, tipo e
round-trip. Conferiu `60s=1m`, `604800s=1w` e `3600s=1h`; catálogos inválidos de zero
e 18 funções e TOML extra foram rejeitados em reprodução em memória.

Execução independente: `.venv/Scripts/python.exe -B -m pytest -q -p no:cacheprovider`:
80 passed em 1,71s. Conclusão reportada: nenhum bloqueador restante na implementação
revisada. A sincronização final dos documentos foi feita pelo coordenador após o parecer.
