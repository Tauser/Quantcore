# Segurança, observabilidade e limites (F9.2)

## Modelo de ameaça (backend local, um usuário)

| Ameaça | Controle | Evidência |
| --- | --- | --- |
| Outro programa ou máquina chama a API | loopback apenas (par e `Host`), token obrigatório com comparação em tempo constante, falha fechada | `tests/test_api.py` |
| Página web alcança a API (DNS rebinding, CORS) | verificação de `Host`, nenhum cabeçalho CORS | idem |
| Vazamento de segredo | token e chave FRED só em `.env` (fora do Git, ACL do usuário), `SecretStr`, logs só com método, rota, status e tempo; backup varrido por segredo | `test_api`, `test_ops` |
| Injeção SQL / travessia de caminho | consultas parametrizadas, nomes validados por regex, lojas abertas em `mode=ro` pela API | `test_api` |
| SSRF e XML malicioso (feeds) | só https, mesmo host, sem IP privado, redirects à mão, DTD/entidades recusados, teto de tamanho | `test_news` |
| Prompt injection | conteúdo externo é dado; validador, sem autoridade financeira | `test_ai`, `test_news` |
| Consulta cara / abuso | página ≤ 500, limite de taxa, streams limitados, handlers pesados em thread pool | `test_api`, carga |
| Ordem real | não existe rota, adaptador, credencial de corretora nem código de execução real | varreduras em `test_paper`, `test_ai`, `test_api` |

Não coberto: um atacante com a conta do usuário no PC (lê o `.env`); criptografia em repouso; TLS (o
tráfego não sai do loopback).

## Achados da revisão independente (2026-12-09), corrigidos

Vaga de SSE que vazava quando o cliente caía antes de ler; no Windows, o loop padrão do Python
(Proactor) **parava de aceitar conexões** após um cliente resetar a conexão (reproduzido; o servidor
usa agora o loop selector); travessia de caminho no restore com manifesto forjado (agora só caminhos
que a própria ferramenta escreve); `install.ps1` podia colar o token na última linha do `.env`; o
limite de taxa podia ser esgotado sem autenticação (autenticação vem antes); `as_of`/`cursor` extremos
davam 500; backup podia levar journals paper (removido: carregam preços); leituras da API abriam
lojas em escrita (agora `mode=ro`).

## Observabilidade

Log estruturado em JSON (rotação), `X-Request-ID`, `/metrics` (requisições por rota/status,
latência p50/p95, CPU, RSS, streams, disco livre, alertas de disco e contas paper), `/ready` por
dataset. Reconexões, lacunas e conflitos aparecem nos relatórios do soak, do paper e dos coletores.

## Medições (não são garantias)

Carga local, uvicorn de um processo, 600 requisições com 8 concorrentes em 2026-12-09: todas 200, 401
sem token, ~64 req/s, p50 ~100 ms e p95 até ~310 ms por rota, RSS ~90 MB. A primeira medição mostrou
`/context` em 5 s (lia todas as vintages) e um `database is locked` ao mudar de modo de journal sob
concorrência; ambos corrigidos antes desta medição. SLOs só devem ser fixados com medição própria.

## Dependências e licenças

| Pacote | Versão | Licença |
| --- | --- | --- |
| fastapi | 0.165.0 | MIT |
| starlette | 1.10.0 | BSD-3-Clause |
| pydantic | 2.14.4 | MIT |
| httpx | 0.29.0 | BSD-3-Clause |
| uvicorn | 0.55.0 | BSD-3-Clause |
| websockets | 16.0 | BSD-3-Clause |
| tzdata | 2026.6 | Apache-2.0 |

Versões travadas em `requirements-dev.lock`. Não foi feita auditoria de CVEs com ferramenta externa:
pendência declarada.
