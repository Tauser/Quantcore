# ADR 0012 — Painel web local e mercado ao vivo em memória (F10)

Aceito em 2026-12-10 (America/Sao_Paulo).

## Contexto

O [ADR 0007](0007-governanca-e-execucao.md) encerrou a autorização em F9 e deixou a interface fora.
O Product Owner autorizou a F10: painel no estilo do TradingView, com o gráfico no centro e o máximo
de dados, ferramentas e funcionalidades que houver fonte para sustentar. A API da F9 só lê candles
gravados em disco, e a regra do projeto é não guardar dados de mercado.

## Decisão

- Painel web local, em PT-BR, somente leitura: React, TypeScript, Vite e Lightweight Charts
  (Apache-2.0, com o crédito ao TradingView na tela). A biblioteca completa do TradingView não é
  licenciada para uso pessoal.
- O painel é compilado para arquivos estáticos e servido pela própria API, na mesma origem e só em
  loopback. Sem CORS e sem CDN.
- Os arquivos da tela (HTML, JS, CSS) são servidos sem token, porque o navegador não o envia ao
  abrir a página. Eles não contêm dados. Toda rota de dados continua exigindo o token, que o painel
  mantém apenas em memória.
- Mercado ao vivo: leitura sob demanda dos endpoints públicos Binance Spot, sem credencial, apenas em
  memória. Nada vai para disco nem para log. Não é um registro point-in-time e não alimenta
  estratégia, risco, backtest ou paper.
- Fora: ordens, dinheiro real, chaves de corretora, Pine Script, rede social e fontes sem licença
  (ações, câmbio). Dispositivos físicos ficam para um plano próprio.

## Incrementos

10.1 base na API e mercado ao vivo; 10.2 gráfico, tipos, tempos, lista de ativos e grade; 10.3
indicadores, desenhos, comparação e replay; 10.4 livro, negócios, derivativos, alertas e rastreador;
10.5 inteligência, paper e laboratório; 10.6 acabamento, acessibilidade e gate.

## Consequências

A regra "sem GUI" do `AGENTS.md` deixa de valer para a F10. Entra uma cadeia de dependências Node no
desenvolvimento do painel; o backend Python não ganha dependência. A fonte de mercado continua única.
O limite de peso da Binance é compartilhado com os demais clientes REST do processo.
