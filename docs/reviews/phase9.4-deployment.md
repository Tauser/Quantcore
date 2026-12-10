# Checkpoint 09.4 — Implantação headless

Estado: `implemented` (sem commit). Referência: [OPERATIONS.md](../OPERATIONS.md).

Scripts PowerShell: `install`, `start`, `stop`, `health`, `backup`, `restore`, `update`, `rollback`,
testados no PC (instalar, subir, health, parar, backup, restore). `update`/`rollback` não foram
exercitados contra um novo commit remoto. Sem serviço do Windows e sem container. Linux e ARM64 não
validados. Nada de Raspberry, ESP ou dispositivo.
