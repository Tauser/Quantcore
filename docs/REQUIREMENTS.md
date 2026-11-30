# Requisitos

O [prompt de origem](INITIAL_PROMPT.md) define os objetivos do produto. Os identificadores abaixo organizam os critérios verificáveis. O [status](PROJECT_STATUS.md) registra o que foi implementado e validado.

| ID | Requisito | Aceite |
| --- | --- | --- |
| F0-01 | Projeto Python 3.14 com pacote `src/quantcore` e configuração por ambiente. | Ambiente virtual executa o pacote e as verificações usando as dependências registradas. Configuração inválida falha explicitamente. |
| F0-02 | Backend headless, API-first e factory de composição. | `GET /api/v1/health` responde ao teste HTTP local. `GET /api/v1/openapi.json` descreve a API versionada. As interfaces de documentação interativa ficam desabilitadas. |
| F0-03 | Contratos fundamentais, UTC e exatidão decimal. | Testes exercitam imutabilidade, serialização, precisão e rejeição de valores fora das invariantes do [contrato](DATA_CONTRACTS.md). |
| F0-04 | Logs estruturados e verificação local. | Logs da aplicação são JSON com timestamp UTC. O verificador executa Ruff, mypy, pytest e pip check no ambiente virtual, com suíte padrão independente de rede. |
| F0-05 | Governança técnica e registro de evidências. | Rastrear o escopo no backlog, documentar a arquitetura, indicar agentes e skills e registrar revisão, resultados e limitações. |

## Requisitos transversais

- Tratar preços, quantidades monetárias e valores financeiros contratuais como `Decimal` exato. Serializar em JSON como texto e rejeitar floats, booleanos e valores não finitos.
- Normalizar timestamps conscientes de fuso para UTC. Manter identificadores, referências de origem e versões suficientes para reproduzir decisões.
- Usar dados sintéticos apenas em testes explicitamente identificados. Relatórios de mercado devem citar entradas observadas e apontar ausências.
- Tratar score técnico como score. Qualquer probabilidade publicada exige calibração estatística e evidência.
- Manter o produto de pesquisa e simulação headless nesta etapa. Entregas futuras dependem dos critérios de saída no [roadmap](ROADMAP.md) e da ordem do [backlog](BACKLOG.md).
