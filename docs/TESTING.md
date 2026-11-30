# Testes e validação

Executar `.venv/Scripts/python.exe scripts/check.py` no Windows e `.venv/bin/python scripts/check.py` em Unix com o ambiente correspondente. O verificador reúne Ruff check, Ruff format --check, mypy, pytest e pip check. O [registro de validação](VALIDATION.md) informa ambiente, comandos, resultados observados e limitações.

| Área da Fase 0 | Evidência de aceite |
| --- | --- |
| Contratos | Testes de invariantes, fronteiras e propriedades com dados sintéticos explicitamente identificados. Cobrir UTC, janela exclusiva, exatidão e tipo JSON de Decimal, coerência OHLC, volume e imutabilidade. |
| HTTP | Testar liveness, contrato OpenAPI, indisponibilidade das interfaces de documentação interativa e forma dos erros. |
| Configuração e logs | Exercitar valores válidos e inválidos e verificar estrutura JSON com tempo em UTC. |
| Ambiente | Registrar Python e dependências, execução dos verificadores e teste local de inicialização. |
| Revisão | Registrar achados de revisão independente e verificar as correções no código e na suíte. |

A suíte padrão roda sem rede. Integrações futuras com fontes reais terão verificações separadas e resultados identificados. Cobertura adicional inclui propriedades matemáticas e paridade incremental, persistência e recuperação, concorrência, cenários temporais e testes de desempenho sob ambiente e carga registrados.
