# Gates e política de qualidade

## Entrada de incremento

Escopo autorizado e dependências verificadas; baseline Git identificável; contratos/ADR lidos; fontes, versões e permissões confirmadas quando relevantes; testes e critérios estabelecidos. Definir o que bloqueia consumo confirmatório e o que pode ser adiado sem contaminar resultados.

## Gate de código

Rodar testes focados e `python scripts/check.py` com Python do venv (Windows `.\.venv\Scripts\python.exe`, Unix `.venv/bin/python`), respeitando README e lock. Registrar comando, runtime, hash, saída, número de testes, Ruff lint/format, mypy, pytest e pip check. Testes padrão sem rede. Se não puder executar, não marcar aprovado. Não reduzir testes ou suprimir falhas para passar gate. Verificar migrações, rollback, concorrência, determinismo, fronteiras e compatibilidade. Não introduzir dependência pesada ou serviço externo sem ADR e medida. Validar API e contratos quando afetados.

## Gate científico

Fórmula/versão/unidade, inicialização, warm-up, janela, dados ausentes, tolerâncias, entradas referenciadas, revisão conhecida no corte, disponibilidade efetiva e cobertura. Referência independente ou cálculo manual e testes de invariantes. Lote versus incremental quando aplicável; não alegar equivalência sem testes. Testar cenário adversarial (future timestamp, revisão tardia, conflito tardio, gap, unidade incorreta, parcial, fonte incompleta). Scores não são probabilidades. Nenhuma promessa de lucro ou alegação de causalidade sem desenho válido.

## Gate operacional

Smoke real proporcional ao incremento quando rede autorizada e fonte disponível, separado de fixtures. Registrar janela, instrumento, contadores, cobertura, integridade e erros. Benchmark reproduzível com ambiente, dados, configuração, duração, throughput, latências p50/p95/p99, memória/CPU e limites. Não extrapolar pico sintético para operação contínua. Testar recuperação e falhas quando módulo persistente. Não confundir `integrity_check=ok` com completude econômica. Operação prolongada, WAL e ARM64 ainda dependem de medição real.

## Gate de revisão e publicação

Inspecionar diff e invariantes críticas; revisão independente por especialista quando possível/justificada, declarar se não ocorreu. Achado bloqueante impede aprovação do escopo afetado. Atualizar docs e handoff com testes, evidências e limitações; registrar pendências e consumidores bloqueados. Verificar branch e remoto após push. Nunca chamar resultados reportados de execução independente. Não aprovar por contagem de testes isoladamente. Estados: `planned`, `in_progress`, `blocked`, `implemented`, `verified`, `integrated`. `verified` exige critérios cumpridos e evidências; `integrated` exige confirmação Git. Escopo parcial deve ter subitens verificados e outros pendentes, sem conclusão artificial.

## Gates integrados

F2: fórmulas, paridade, registry, feature PIT e integração. F3: evidências, falsos positivos, abstenção, fusão sem duplicação e replay. F4: estratégias e risco separados, decisões reproduzíveis e limites testados. F5: execução simulada causal, custos, métrica independente, pesquisa controlada. F6: seleção separada do teste final, sensibilidade e robustez. F7: ledger e reconciliação sob falha; somente paper. F8: fontes verificadas, vintages, on-chain, notícias, IA rastreável, estudos e fusão. F9: API, segurança, capacidade, backup/restore, recuperação, portabilidade e implantação declarada. Não iniciar frontend/hardware por conta própria após F9.
