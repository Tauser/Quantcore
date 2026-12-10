# Operação no Windows (F9.3 / F9.4)

## Comandos (`scripts\ops\`)

| Script | O que faz |
| --- | --- |
| `install.ps1` | cria o venv (Python 3.14), instala o lock e, na primeira vez, um token em `.env` (ACL só do usuário) |
| `start.ps1 [-Port]`, `stop.ps1` | sobe/para a API em `127.0.0.1` (PID em `.artifacts\ops`; logs rotacionados) |
| `health.ps1` | liveness e disponibilidade por dataset, com o token |
| `backup.ps1 [-Destination]` | backup consistente (padrão `..\QuantCore-backups`) |
| `restore.ps1 -Backup <pasta> [-Target] [-Force]` | verifica e restaura (padrão: pasta separada para conferir) |
| `update.ps1`, `rollback.ps1` | fast-forward + gate; volta ao commit anterior (checkout destacado, sem descartar nada) |

Sem serviço do Windows e sem container. Linux e ARM64 **não** foram validados.

## Painel web (F10)

Requer Node.js 22 ou mais novo só para compilar. `install.ps1` compila `web/dist`; a API o serve em
`http://127.0.0.1:8000/` (o painel pede o token de `.env`). Depois de recompilar, reinicie a API.

```powershell
cd web; npm ci; npm test; npm run build
```

Se a compilação falhar, `install.ps1` avisa e instala só a API; `update.ps1` e `rollback.ps1` terminam
com erro e mantêm o marcador de atualização falha.

Para desenvolver, `npm run dev` abre em `127.0.0.1:5173` e repassa `/api` para a API na porta 8000.

## Backup

Lista fechada: lojas de macro, notícias e on-chain e o registry. **Nunca** entram dados de mercado
(candles e journals paper, que carregam preços) nem segredos (`.env`, token);
cada backup é varrido em busca do token antes de ser publicado. Cópia por API de backup do SQLite,
`integrity_check` e hash no manifesto. Retenção: `python -m quantcore.ops retention <pasta> --keep 7`
apenas **lista**; só apaga com `--apply`, o que exige a sua aprovação.

## Durabilidade do SQLite

WAL só em versões corrigidas (ADR 0004). Este PC tem SQLite 3.50.4, **afetado**: todas as lojas usam
DELETE + `synchronous=EXTRA` (as da F7/F8 usavam WAL por engano e foram corrigidas na F9). Medição
em 2026-12-09, 2.000 commits pequenos com leitor concorrente: DELETE/EXTRA 394 commits/s (p50 2,1 ms,
p95 2,9 ms), WAL/FULL 2.036/s (p50 0,47 ms) — WAL só será ligado automaticamente quando o SQLite do
Python for 3.50.7+. Morte do processo no meio da transação e disco cheio simulado preservaram os
commits e `integrity_check` nos dois modos. Atualizar o Python/SQLite destrava o WAL.

Parquet/DuckDB: não adotados; nenhuma medição justificou.

## Soak

`scripts\soak_memory.py --minutes 60` roda o pipeline real com candles públicos **em memória** (journal
paper em `:memory:`), sem escrever dado de mercado nem em log; guarda só o resumo (duração, contagens,
reconexões, erros, recursos). 24 h é opcional e exige o PC sem suspensão.

## Limites

Coletores contínuos, retenção de logs de coleta e disco por trades/book não foram exercitados (não há
coleta persistente). Os 68 candles legados fora de ordem continuam sem o original para resolver.
