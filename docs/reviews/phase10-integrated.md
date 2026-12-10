# Gate F10 — painel web local

2026-12-10. Escopo: [ADR 0012](../adr/0012-painel-web-e-mercado-ao-vivo.md), incrementos 10.1 a 10.6.

## Evidências

- `scripts/check.py` no Windows (Python 3.14): Ruff, mypy, pytest e `pip check`.
- `web/`: `npm test` (funções puras) e `npm run build`.
- Smoke real Binance Spot e USD-M, registrando só contagens; 43 indicadores em 1m e 1h.
- Conferência no navegador integrado com dados públicos.
- Revisão independente (subagente em separado, somente leitura, sem revisor humano) sobre
  `0689fd5..2297ce0`. Não achou falha de token ou loopback, travessia de caminho, SSRF, injeção de
  parâmetros nem XSS. Achou 2 bloqueantes e 10 não bloqueantes.

## Achados e tratamento

| Achado | Tratamento |
| --- | --- |
| B1 desenhos saltavam com indicador ativo | indicadores e comparação cortados na primeira vela carregada |
| B2 preços muito baixos exibidos como zero | casas decimais lidas também em notação exponencial; precisão pela página inteira |
| Gráfico vazio marcado como ao vivo | recarrega enquanto não houver velas |
| Leitura ao vivo presa ao orçamento de coleta | painel usa 2.400 de peso por minuto |
| Limite de 6 conexões do navegador | só o gráfico selecionado usa SSE; os demais consultam a cada 3 s |
| Replay zerava ao trocar de ativo | reposiciona quando as velas chegam |
| CPU sem teto nos indicadores | período até 200 (100 nos três mais caros) e duas contas por vez |
| Par deslistado parava todos os alertas | cotação ignora o par e a tela avisa |
| Atualização não recompilava o painel | `update`, `rollback` e `install` compilam sem derrubar a instalação |
| Buracos na comparação | releitura completa quando há salto |
| Textos de liquidações e perpétuo | estado da conexão e prefixo 1000 informados |
| `sNaN` gerava 500; livro vazio derrubava a tela | corrigidos |

A correção dos achados não passou por segunda revisão independente.

## Limites

- Dados ao vivo não são point-in-time e não alimentam estratégia, risco, backtest ou paper.
- USD-M segue só para observação (ADR 0008). A corretora publica só parte das liquidações; nenhuma
  foi observada nos testes reais.
- Alertas só funcionam com o painel aberto. Várias abas ainda disputam o limite do navegador.
- O indicador mais caro ainda leva alguns segundos no período máximo.
- Acessibilidade conferida à mão (rótulos, teclado, contraste); sem ferramenta automática.
- Sem Pine Script, ordens, ações, câmbio ou `anchored_vwap`. Nenhuma estratégia está aprovada.
