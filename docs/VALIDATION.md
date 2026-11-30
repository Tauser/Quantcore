# Validação da Fase 0

Data local: 2026-11-29, America/Sao_Paulo. Ambiente: Windows, CPython 3.14.4.
As saídas brutas usam timestamps UTC, portanto registram 2026-11-30 nesta execução.

## Evidências finais

| Comando / verificação | Resultado observado |
|---|---|
| `python scripts/install_local.py` no venv | Build editable e instalação quant-core 0.1.0 aprovados |
| `python scripts/check.py` no venv | Exit 0; saídas em [phase0-checks.json](evidence/phase0-checks.json) |
| Validador de projeto | 19 perfis TOML e oito referências de skills válidos |
| `python -m ruff check .` | All checks passed |
| `python -m ruff format --check .` | Sem alterações necessárias |
| `python -m mypy` | Sem erros em seis arquivos do pacote |
| `python -m pytest` | 80 passed em 1,77s |
| `python -m pip check` | No broken requirements found |
| `python scripts/smoke_api.py` | HTTP real loopback: health=200, OpenAPI=200; encerramento confirmado |
| `skill-creator/scripts/quick_validate.py` | Oito skills locais válidas, executado com Python 3.14 instalado e PyYAML disponível |
| Codex CLI `app-server --strict-config --print-startup-config` | Exit 0 |
| Codex app-server `config/read` com cwd do projeto | Camada local habilitada; Astra/xhigh; quatro agentes; max_depth=1 |
| Revisão independente | 80 testes em execução separada, 1,71s; reproduções adicionais aprovadas |

Os tempos são observações desta máquina, não benchmarks. A suíte usa dados sintéticos
somente dentro de tests; testes HTTP padrão usam ASGITransport sem socket. O smoke
separado usa socket loopback efêmero e não se conecta a exchange.

## Problemas encontrados e corrigidos

- Alias WindowsApps de Python indisponível: usado o executável 3.14.4 real instalado.
- TEMP do sandbox com chaves quebrava setuptools: temporário de build local ao projeto.
- TestClient de Starlette emitia depreciação do cliente httpx: suíte usa ASGITransport.
- Validação original aceitava coleta anterior à janela e estado final prematuro.
- Validação numérica podia recusar Decimal finito além de float e aceitar separadores.
- Grafias equivalentes de timeframe criavam identidades diferentes.
- Gate do catálogo podia passar com zero agentes; agora exige 19, nomes seguros e
  correspondência exata com os arquivos TOML antes de escrever configurações.

Veja detalhes em [revisão](reviews/phase0.md). O comando de servidor desativa access
logs para não registrar URLs e queries; logs da aplicação contêm eventos fixos.

## Limites da evidência

Não foram verificados dados reais da Binance, persistência, recuperação, desempenho
de estratégias, carga, autenticação, Linux ou ARM64. São fases futuras, não testes
ignorados de funcionalidades existentes.

Configuração geral carregada e perfis TOML válidos não comprovam autocarregamento
individual de perfis na conversa em andamento. A ferramenta de colaboração expõe
modelos/esforços explícitos, mas não um seletor de perfil registrado. Os subagentes
reais trabalharam com instruções e modelos solicitados; o modelo servido efetivamente
não tem confirmação independente. Iniciar nova sessão para verificar reconhecimento
dos novos perfis é uma pendência operacional explícita, não uma validação concluída.

Nenhuma alteração global de configuração, publicação remota ou operação financeira.
