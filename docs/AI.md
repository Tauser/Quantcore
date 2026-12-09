# Camada de IA — explicações e relatórios (F8.4)

Pacote `quantcore.ai`. Interpreta **saídas estruturadas que o sistema já produziu** e as
transforma em texto citável. Não calcula, não decide e não tem autoridade financeira: não altera
risco, não importa execução nem rede, não envia ordens. Não há provedor pago nem chamado por padrão.

| Módulo | Conteúdo |
| --- | --- |
| `contracts.py` | `Evidence` (id estável, tipo observado/estimativa/inferência/hipótese, números como texto exato, corte), `Pack` (evidências, ausências, versões), `Report` (seções de afirmações citadas) |
| `adapters.py` | estratégia, risco, macro e notícias viram evidência a partir de campos estruturados, nunca de texto livre |
| `prompt.py` | regras no sistema, dados num bloco `<data>` delimitado, texto externo limpo, redigido e, se parecer instrução, omitido |
| `providers.py` | contrato `Provider`; `OfflineProvider` (padrão, sempre indisponível), `ScriptedProvider` (testes); timeout em thread |
| `validate.py` | schema, citações, números, certeza máxima, proibições, ausências |
| `report.py` | `generate`: provedor primeiro, relatório determinístico sempre disponível; `deterministic_report` |
| `evaluate.py` | avaliação do validador em casos independentes; não executa modelo |
| `redact.py` | segredos fora do prompt e dos logs |

## O que o validador exige

Cada afirmação cita evidência existente (`uncited_claim`, `unknown_reference`); só repete números
presentes na evidência citada, ignorando datas, ids e rótulos de versão (`number_not_in_evidence`);
não é mais certa que a evidência: fato exige observado (`overclaim`); sem probabilidade, previsão
de preço, causalidade afirmada como fato (só como hipótese) nem instrução de trade
(`probability_claim`, `prediction`, `causal_claim`, `trade_instruction`); o relatório declara todas
as ausências do pack e nenhuma inventada (`absence_omitted`, `unknown_absence`). Qualquer violação,
timeout, falha, resposta grande demais ou provedor ausente devolve o relatório determinístico com o
motivo; o modelo não tem segunda chance.

## Fallback determinístico

Reproduz a evidência agrupada por certeza, mais contradições, riscos e ausências, em PT-BR ou EN. É
construído só a partir do pack e passa no validador por construção (testado). Logs levam provedor,
tamanhos e códigos de violação, nunca conteúdo.

## Limites

- Nenhum provedor real foi integrado ou chamado: não há qualquer afirmação sobre a qualidade de um
  modelo. Um adaptador real exige autorização (pode custar) e fica na raiz de composição, fora deste
  pacote.
- O validador é sintático/numérico: não verifica o sentido de uma frase; "inferência" e "hipótese"
  dependem do rótulo do autor. Números por extenso ("quatro") não são conferidos.
- Estratégia e risco entram como evidência de saídas simuladas; não são recomendações.
