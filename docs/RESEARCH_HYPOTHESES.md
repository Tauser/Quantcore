# Hipóteses de pesquisa e Event Study Engine

Registro inicial do [MI-10](REQUIREMENTS.md#inteligência-multidimensional-planejada).
O protocolo está implementado na 05.4 ([EVENT_STUDY.md](EVENT_STUDY.md)). EH-03 tem protocolo, mas não é avaliável com os dados atuais; EH-05 e SES-01 foram executados de forma exploratória e retrospectiva e saíram inconclusivos ([checkpoint](reviews/phase5.4-event-study.md)). Nenhuma hipótese foi apoiada ou refutada.

| ID | Hipótese testável | Evento, resposta e principais controles |
| --- | --- | --- |
| EH-01 | Intervalos longos entre blocos ou congestionamento do mempool se associam a mudanças de volatilidade ou liquidez de BTC. | Usar primeira observação disponível de cada evento e definir limiares no desenvolvimento. Medir volatilidade, spread ou profundidade pós-evento contra janelas equivalentes por sessão, regime e eventos macro. |
| EH-02 | Halvings se associam a retornos ou volatilidade anormais de BTC nas janelas declaradas. | Identificar bloco e disponibilidade efetiva. Avaliar antecipação, tendência pré-evento e controles de mercado. Tratar a amostra pequena como limitação e reportar inconclusão quando cabível. |
| EH-03 | Extremos de funding ou open interest antecedem alterações na incidência de squeezes e na liquidez. | Padronizar contratos e janelas por exchange. Definir desfechos verificáveis e comparar com períodos de volatilidade e volume semelhantes. Exposições, desfechos e limites preparados na F3.3 ([preparação EH-03](reviews/phase3.3-derivatives-intelligence.md#preparação-eh-03-para-a-f5)). |
| EH-04 | Surpresas de inflação, payroll ou juros se associam a retorno, volatilidade ou spread de criptoativos. | Usar primeira divulgação, consenso demonstravelmente disponível antes do evento e calendário versionado. Controlar anúncios sobrepostos e sessão. |
| EH-05 | Padrões de book definidos como possíveis sweeps, stop hunts ou SMC/ICT se associam a reversão ou continuação após o evento. | Definir sequência observável de preços, trades e book. Comparar com eventos de volatilidade semelhante e registrar falsos positivos, gaps e explicações alternativas. Definições, controles e taxas reais preparados na F3.4 ([preparação EH-05](reviews/phase3.4-anomaly-cross-venue.md#eh-05)). |
| EH-06 | Notícias confirmadas de falhas, insolvências ou mudanças regulatórias se associam a retornos anormais ou a redução de liquidez. | Agrupar republicações pelo evento original. Usar primeira disponibilidade verificável e controlar anúncios simultâneos e viés de cobertura. |

## Protocolo mínimo planejado

1. Antes da avaliação, registrar versão, universo, hipótese nula, desfecho
   primário, critérios de inclusão, janelas de estimação e evento, benchmark,
   controles, regra de exclusão e família de testes.
2. Montar a amostra point-in-time com horários de evento, publicação, coleta e
   disponibilidade. Tratar vintages, atrasos, dados ausentes, eventos sobrepostos,
   sazonalidade, seleção, survivorship e dependência entre observações.
3. Congelar definição e parâmetros antes da janela fora da amostra. Reportar
   tamanho e cobertura da amostra, efeito, intervalo de confiança com método
   adequado à dependência, ajuste de múltiplos testes, placebos e sensibilidade.
4. Guardar referências de entradas, versões, decisões de exclusão e resultado
   (apoio, refutação ou inconclusão segundo critério predefinido). Interpretar
   associações como tais. Uma alegação causal exige desenho e identificação próprios.
