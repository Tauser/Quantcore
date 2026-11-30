# QUANT CORE — handoff

Atualizado em 2026-11-30 (America/Sao_Paulo).

- **Estado:** Fase 0 concluída e preservada. Auditoria externa aprovada com
  ressalvas, conforme informado pelo usuário. Fases 1–9 planejadas.
- **Última entrega:** expansão documental para dez motores de inteligência de
  mercado (MI-01 a MI-10). Requisitos, arquitetura, contratos futuros, roadmap,
  backlog e especialidades dos 19 perfis atualizados. Novos documentos de fontes,
  hipóteses e fusão e ADR 0002 constam no [status](docs/PROJECT_STATUS.md).
- **Decisões:** manter o monólito modular com evidências versionadas, fusão
  point-in-time e Event Study offline. Primeiros incrementos de fusão na F3 e
  estudos na F5, com contexto ampliado na F8. Preservados código e harness,
  incluindo política de modelos, esforço, delegação e geração dos perfis.
- **Validação:** `.\.venv\Scripts\python.exe scripts/check.py` passou no Python
  3.14.4 com 80 testes, Ruff, mypy, pip check, 19 perfis e oito referências de
  skills. Na entrega anterior, o app-server confirmou a configuração por
  `config/read` e os pares de modelo e esforço por `model/list`.
- **Limitações:** cobertura, custo, latência, histórico e licenças dos datasets
  requerem qualificação por fonte. Autocarregamento individual dos perfis segue
  sem confirmação observável.
- **Próxima tarefa:** aguardar autorização para a Fase 1. Quando autorizada,
  qualificar a fonte pública da Binance e começar pelo OHLCV spot.
