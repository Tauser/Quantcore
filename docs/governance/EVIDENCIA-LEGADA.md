# Evidência da Fase 1.3 — arquivos originais

A auditoria 1.6 confirmou as 68 ocorrências na cópia de trabalho e
preservou os hashes dos originais. [Execução](../reviews/phase1.6-market-data.md)

O usuário enviou os arquivos `market-soak.sqlite3` e `market-soak.jsonl` nesta conversa. Na preparação do pacote, o SQLite original foi aberto somente para leitura (`mode=ro&immutable=1`), com `PRAGMA integrity_check = ok`, 7.408 linhas na tabela `candles` e 68 candles finais com `available_at` anterior a `end_time` (comparação SQLite julianday dos campos JSON). A consulta não altera o banco. Não reproduzimos aqui todo o teste de uma hora nem verificamos de novo todos os indicadores relatados.

| Arquivo | Bytes | SHA-256 |
| --- | ---: | --- |
| market-soak.sqlite3 | 5775360 | e166db12b1d57eb90230e0ebb4026c5c83d88b947494d61444c2be49b5c8e42d |
| market-soak.jsonl | 2551945 | 5f1435c8bf324cf9e8ec821a3de2b7765ef5210c8328da500fa5c7f6e7b62cc3 |

O relatório anterior registrou 7.406 finais, zero lacunas internas e offset final saudável, com salto de relógio; são evidências históricas relatadas, a confirmar pelo gerente se necessário. O banco não estava disponível no workspace do Codex na F1.5. O ZIP não contém os dois arquivos originais. O usuário pode colocar uma **cópia** deles na pasta local `data/` (ou outro local não versionado). Conferir hash do original antes de trabalhar; não incluir arquivos de dados no Git. Não aplicar migração sobre o original: criar cópia de trabalho, verificar integridade, consultar a documentação e o comando `audit-spot-candles --help` da versão real, executar auditoria e registrar resultado/identidades e qualidade. Preservar timestamps e versões. Se o arquivo não estiver disponível ou hash divergir, registrar limitação e bloquear leitura confirmatória dos registros afetados; não inventar auditoria. A falta do banco não bloqueia o uso de outros datasets comprovadamente qualificados.
