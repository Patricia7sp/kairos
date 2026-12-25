# Experiência diária do Kairos • 12 de dezembro de 2026

Este plano complementa o [plano mestre](2026-11-02-kairos-fase2-plano-mestre.md). A frente de experiência usa a branch `feat/experiencia-kairos` a partir de `547cca7`. Segurança, restauração, isolamento de projetos e validação no destino mantêm seus critérios de aceite. Não há migração destrutiva de armazenamento neste incremento.

## Primeiro ciclo integrado no [PR 173](https://github.com/Patricia7sp/kairos/pull/173)

[Comparação visual e protocolo de validação](../reports/experiencia-2026-12-12/README.md) · [Inventário do acervo](../reports/acervo-kairos.md)

| Prioridade | Entrega na branch | Aceite e limite |
| --- | --- | --- |
| P0 | Início, navegação por quatro grupos, acesso global à voz, tokens e layout responsivo | Indicadores de dados reais, acesso ao chat e à próxima atividade, temas e teclado. Validar as 15 páginas em 390, 900 e 1400 px. |
| P0 | Chat comum com sessão ativa, histórico, busca, rascunhos, novo chat e menu da conversa | F5 mantém conversa, modelo e texto na aba. Reabrir a aplicação autenticada deve retomar uma conversa válida. Histórico no servidor, favoritos no navegador e rascunhos na aba. Nunca recuperar sessões protegidas ou de execução como chat comum. |
| P0 | Seletor na conversa, descoberta pública do OpenRouter, favoritos e capacidades | Troca explícita preserva o histórico e o padrão global. Exibir preço ausente e exigência de chave. Nunca cair automaticamente em um modelo pago. |
| P0 | Escrita, interrupção, identificação do modelo e consumo por resposta | Shift+Enter insere linha, Enter envia, seta para cima recupera texto, Esc interrompe o fluxo normal. Testar admissão e desconexão antes da primeira resposta. |
| P0 | Assistente Central, nome provisório Magneto | Texto e voz devem compartilhar sessão e modelo. Pedir consentimento para reconhecer voz e permitir revisar a transcrição. Primeira versão limita o envio a modelos indicados como gratuitos. Não executa ferramentas nem delega a especialistas. |
| P1 | Comparação das skills versionadas com o espelho do Hermes | Inventário reproduzível com caminhos, hashes, dependências e divergências. Conferir a instalação Ubuntu e executar testes de compatibilidade antes de considerar a migração validada. |

Astra trabalhou na interface e no chat, Luna na voz, Terra no acervo e Opus 5.5 na análise de integrações e de cancelamento. A coordenação integrou o servidor, a navegação e o Playwright. A revisão independente cabe ao Fable 5.2. A aprovação depende dos resultados no mesmo código.

## Segundo ciclo

O [consumo por conversa](../../providers-e-chat.md#consumo-por-conversa), integrado
no [PR 176](https://github.com/Patricia7sp/kairos/pull/176), usa as
medições persistidas por modelo. A jornada Playwright passou em
[390 px](../reports/consumo-conversa/390.png), [900 px](../reports/consumo-conversa/900.png)
e [1400 px](../reports/consumo-conversa/1400.png). As capturas usam dados de teste
com dois modelos, duas chamadas e preço desconhecido. A verificação inclui
recarregar a página, criar outra conversa e recuperar a anterior.

O resumo por conversa não resolve o consumo diário e mensal. Para calcular
esses períodos, registrar o horário das medições de cada turno e distinguir
dias sem dados de dias sem consumo. Preservar os totais acumulados existentes
e conferir a soma por período antes de usar os dados para alertas de orçamento.

### Descoberta de gratuitos no chat

O [atalho do OpenRouter](../../providers-e-chat.md#modelos-e-openrouter),
integrado no [PR 187](https://github.com/Patricia7sp/kairos/pull/187),
consulta o catálogo público sem chave e mantém a conversa e a seleção.
Em 13 de dezembro de 2026, o Playwright encontrou 12 opções entre 466 modelos
de texto no perfil temporário e recuperou os mesmos identificadores após F5.
O total varia com o provedor. Veja as capturas de
[390 px](../reports/descoberta-gratuitos/390.png),
[900 px](../reports/descoberta-gratuitos/900.png) e
[1400 px](../reports/descoberta-gratuitos/1400.png).

Para repetir a conferência, use um perfil sem chaves, abra o seletor do chat,
acione **Buscar gratuitos do OpenRouter** e confira o aviso de atualização.
Recarregue, filtre novamente por OpenRouter e gratuitos e compare os IDs.
A consulta pública não testa inferência. A jornada em `qa/chat.spec.js`
exercita a geração com transporte HTTP local e dados de teste para verificar
a continuidade, a chave inválida e o filtro de preços contraditórios.

### Fixação no histórico integrada no [PR 189](https://github.com/Patricia7sp/kairos/pull/189)

O menu de cada conversa comum permite [fixar e desafixar](../../providers-e-chat.md#fixar-uma-conversa)
sem abrir a conversa. Usa a mesma seleção persistida da página **Conversas**.
O Playwright criou duas conversas, fixou a mais antiga e confirmou a ordenação
após F5. Depois de desafixar e recarregar, a conversa voltou à posição anterior.
A conversa ativa e o rascunho foram preservados nos dois casos.
As capturas de [390 px](../reports/fixar-chat/390.png),
[900 px](../reports/fixar-chat/900.png) e [1400 px](../reports/fixar-chat/1400.png)
usam o provedor de teste local.

### Exportação pelo histórico do chat

A [exportação em Markdown e JSON](../../providers-e-chat.md#exportar-uma-conversa-pelo-chat)
reutiliza os formatos da página **Conversas**. O teste em `qa/chat.spec.js`
baixa os dois arquivos da conversa fixada depois de recarregar a página.
Confere o conteúdo e verifica se a conversa aberta e o rascunho ficaram de fora.
O Playwright confirmou o retorno do foco ao menu com dados do provedor de teste
em [390 px](../reports/exportar-chat/390.png), [900 px](../reports/exportar-chat/900.png)
e [1400 px](../reports/exportar-chat/1400.png).
A exportação em PDF continua no ciclo de produtividade.

### Pastas e favoritas no histórico

O menu [Organizar…](../../providers-e-chat.md#organizar-conversas-em-pastas-e-favoritas)
guarda pasta e favorito por conversa no banco do perfil. A consulta aplica os
filtros antes da paginação. A lista de pastas independe do texto pesquisado.
A jornada em `qa/chat.spec.js` organiza outra conversa, recarrega a página,
combina os filtros e remove a organização sem trocar a conversa ativa nem
perder o rascunho, em 390 px e 1400 px.

A entrega exige [backup antes da migração](../../providers-e-chat.md#backup-e-rollback).
O cliente anterior recusa a versão nova do banco. Duplicação e exportação
em PDF seguem pendentes no ciclo de produtividade.

## Sequência de execução

| Ciclo | Frentes que podem avançar juntas | Dependências e prova de aceite |
| --- | --- | --- |
| 2 • produtividade | Pastas, projetos, favoritar e duplicar conversas, títulos automáticos, exportação PDF e anexos. Edição e regeneração, cópia, Markdown, matemática, diagramas e código. | Reaproveitar biblioteca de sessões, exportações JSON/Markdown e compartilhamento. Isolar por projeto e por usuário. Validar mover, reabrir, colar e arrastar arquivos, excluir e reter contexto em outro dispositivo autenticado. Definir retenção dos rascunhos antes da persistência entre dispositivos. |
| 2 • modelos e custos | Conexões por conta permitidas, APIs, descoberta local, filtros de compatibilidade, parâmetros, comparação de respostas. Consumo por mensagem, conversa, agente, dia e mês, latência, velocidade, erros, contexto e alertas de orçamento. | Partir do [levantamento de provedores](../reports/experiencia-2026-12-12/README.md#provedores). Validar revogação, renovação, falhas, recusa de cobrança inesperada, cotas e origem do preço. Demonstrar login e geração somente em modalidades autorizadas. |
| 2 • voz | Teste físico em português e inglês, qualidade e custo de reconhecimento local e remoto, nome e voz configuráveis, velocidade e entonação. | Medir latência e verificar consentimento, feedback de erro, parada e recuperação de contexto em navegador compatível. |
| 3 • especialistas | Meus Assistentes com perfil, instruções, avatar, modelos e alternativas, documentos, memória, permissões, skills, ferramentas, voz, rotinas, histórico e orçamento. Central de skills, integrações e MCPs. | Reutilizar contratos de ferramentas e inventário. Comprovar criação sem código, descoberta por intenção, execução autorizada e evidência de quais especialistas contribuíram. Incluir origem, versões, dependências, frequência e sucesso. |
| 3 • conhecimento | Memória imediata, conversacional, episódica, semântica, pessoal, de projeto, individual e compartilhada. Avaliar Mem0, Supabase e recuperação vetorial. | Criar, consultar, editar, compartilhar sob autorização, excluir e verificar ausência da informação no índice e em outros escopos. |
| 4 • coordenação | Telegram, agenda, Escala, servidor, pesquisa, automações, projetos e painel de tarefas. Voz contínua, detecção de fala, interrupção natural, ativação opcional, forma de onda real, tela cheia e minimização. | Validar cada integração com permissões mínimas, consolidar fontes e estados dos subagentes. Microfone desligável e nenhuma alegação de ação sem recibo do serviço. |
| 4 • interfaces geradas | Gráficos, indicadores, tabelas, calendários, kanbans, cronogramas, Mermaid, mapas, comparativos, relatórios, formulários e painéis ao vivo. | Componentes registrados com esquema de dados validado. Exibir no chat e na voz, expandir, salvar, atualizar, reutilizar e exportar. Isolar qualquer execução dinâmica. |
| 5 • consolidação | Regressão, acessibilidade, performance, revisão visual, segurança, documentação, instalação e restauração no destino. | Exigir jornadas reais, confirmação da reabertura coordenada e dos limites da coleta, revisão independente, suíte local e CI no SHA publicado, deploy e smoke. Registrar o que depende de credenciais ou hardware. |

## Retomada

Consultar primeiro o estado da branch e do PR no GitHub, as alterações concorrentes, o relatório e os checks do SHA atual. Os arquivos desta frente estão em `kairos_web/ui`, transporte e metadados Web, descoberta do OpenRouter, testes e `qa/`. Coordenar as mudanças no servidor com os responsáveis pelos demais PRs antes de integrar. O CI executa os testes do PR. A continuidade de agentes fora de uma sessão depende da infraestrutura de orquestração existente.
