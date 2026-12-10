# Checkpoint 09.2 — Segurança e observabilidade

Estado: `implemented` (sem commit). Referência: [SECURITY.md](../SECURITY.md).

Modelo de ameaça, controles e medições em SECURITY.md. Carga local: 600 requisições, 8 concorrentes,
todas 200, 401 sem token, p95 ~280 ms. Revisão independente (subagente, sem revisor humano): 3
bloqueantes e os não bloqueantes relevantes corrigidos com teste. Pendências: auditoria de CVEs com
ferramenta externa; `/context`, `/news` e `/onchain` leem a série inteira antes de cortar (custo cresce
com o histórico).
