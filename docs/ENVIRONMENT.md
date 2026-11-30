# Ambiente observado

Data: 2026-11-29, America/Sao_Paulo. Diretório inicial vazio, Windows/PowerShell.

| Componente | Observação |
|---|---|
| Python | 3.14.4 em .venv, escolhido pelo usuário |
| Base | C:\Users\Tauser\AppData\Local\Python\pythoncore-3.14-64\python.exe |
| Outro Python detectado | 3.11.9; substituído antes da implementação |
| Git | 2.56.0.windows.2 |
| Codex CLI | 0.171.0-alpha.13.2 |
| App instalado | 26.1120.6357.0 |
| Runtime | FastAPI 0.165.0, Pydantic 2.14.4, Uvicorn 0.55.0 |
| Checks | pytest 9.2.0, Hypothesis 6.170.24, Ruff 0.17.6, mypy 1.20.2 |

Os aliases python/py do PATH falharam no sandbox. Usou-se o executável real instalado,
sem alterar PATH, execution policy ou configuração global. Dependências obtidas do
PyPI no venv após elevação pontual de rede aprovada pelo mecanismo automático.
O lock registra resolução Windows/Python3.14; Linux/ARM64 ainda não validados.

Ferramentas usadas: shell, patch, Python, Git, web oficial e subagentes nativos.
GitHub e ferramentas do app Codex estão expostos, mas nenhum remoto foi publicado.
Não foi identificada ferramenta PostgreSQL dedicada; nenhum MCP, banco externo,
Redis ou Docker foi instalado. Outros plugins disponíveis não eram necessários.

O helper do manual Codex falhou por DNS sob sandbox; documentação oficial consultada
pela ferramenta web. O app-server validou config estrita com exit 0, emitindo avisos
de acesso a caches globais. Não se alterou configuração global para resolver avisos.
Uma consulta local `config/read` fora do sandbox confirmou a camada do projeto ativa,
Astra/xhigh, quatro agentes e profundidade um. A consulta inicial dentro do sandbox
expirou no handshake; a execução com elevação pontual retornou normalmente.
Perfis gravados, modelos anunciados e seleção efetiva são fatos distintos; veja
AGENT_REGISTRY.md. Resultados finais de testes estão em VALIDATION.md.

Setuptools falhou inicialmente porque o TEMP do sandbox contém chaves. O instalador
local `scripts/install_local.py` usa `.artifacts/build-tmp` apenas no subprocesso,
sem mudar variáveis persistentes. A instalação editable em Python 3.14 então passou.
