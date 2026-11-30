# QUANT CORE

Backend modular de pesquisa quantitativa para criptomoedas. A fundação fornece
contratos, configuração, logs e API de saúde. Sem GUI, ordens financeiras reais ou
coleta de mercado nesta entrega. Veja [status](docs/PROJECT_STATUS.md).

## Preparar e validar

Python **3.14**, validado com 3.14.4 no Windows. No PowerShell, na raiz:

```powershell
# Use o caminho do seu Python 3.14 em outra máquina.
& 'C:\Users\Tauser\AppData\Local\Python\pythoncore-3.14-64\python.exe' -m venv .venv
.\.venv\Scripts\python.exe -m pip install --index-url https://pypi.org/simple -r requirements-dev.lock
.\.venv\Scripts\python.exe scripts/install_local.py
.\.venv\Scripts\python.exe scripts/check.py
```

Não é necessário ativar o venv ou alterar execution policy. Em Linux, use
`python3.14 -m venv .venv` e `.venv/bin/python`; plataforma ainda não validada.
O lock fixa versões diretas e transitivas resolvidas no Windows, sem hashes de
artefatos. Atualizações exigem nova validação.

## Executar localmente

```powershell
$env:QUANTCORE_LOG_LEVEL = 'INFO'
.\.venv\Scripts\python.exe -m uvicorn quantcore.api:create_app --factory --host 127.0.0.1 --port 8000 --no-access-log
```

Em outro terminal:

```powershell
Invoke-RestMethod http://127.0.0.1:8000/api/v1/health
Invoke-RestMethod http://127.0.0.1:8000/api/v1/openapi.json
```

Health verifica apenas resposta da aplicação. Swagger/ReDoc desabilitados.
`.env.example` é referência: a aplicação lê o ambiente do processo, não carrega .env.
Não há autenticação nesta fundação; manter o serviço em loopback.

## Organização

- `src/quantcore/`: pacote instalável; domínio independente da API.
- `tests/`: testes isolados com dados sintéticos identificados.
- `scripts/`: gates e validação/geração dos perfis.
- `.codex/agents/` e `agents/catalog.json`: 19 perfis versionados.
- `skills/`: oito workflows que cobrem as áreas do prompt.
- `docs/`: requisitos, arquitetura, ADRs, backlog e evidências.

Gates guardam saídas em `.artifacts/checks.json` (não versionado). Motores futuros
serão criados nas fases correspondentes. Consulte [arquitetura](docs/ARCHITECTURE.md),
[roadmap](docs/ROADMAP.md), [agentes](docs/AGENT_REGISTRY.md) e [validação](docs/VALIDATION.md).
