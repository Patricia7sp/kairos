# E2 de leitura — painel do assistente

Base `c88caea17594526f0c6250478772d9883ea94ecf`. Este desenho detalha a primeira entrega do painel. [Especificação E2](2026-11-02-kairos-evolucao-v0.2.md#6-experiência-do-assistente-e-dashboard) · [Plano mestre](../plans/2026-11-02-kairos-fase2-plano-mestre.md#e2-interface-própria-e-dashboard)

## Entrega

O operador escolhe um projeto e acompanha o resumo do dia, o estado das tarefas, aprovações pendentes, agendamentos e cobertura das auditorias. Cada dado indica sua origem e sua última atualização. O resumo usa dados persistidos e pode ser entendido sem abrir a conversa.

A entrada **Assistente** fica no grupo **Agente**, com a mesma navegação, cartões, tipografia e controles da interface atual. A página abre diretamente em `#/assistente`. O cabeçalho tem o seletor de projetos e o período. Abaixo vêm o resumo, a lista de tarefas e a cobertura de auditoria. Em telas estreitas, as seções ficam em uma coluna e os dados de uma tarefa aparecem em blocos rotulados. O foco permanece no controle ativo em atualizações e o leitor de tela recebe avisos de reconexão e falha. As ações continuam disponíveis nas telas existentes, acessíveis por links autorizados.

## Abordagens consideradas

- Compor a visão no navegador com respostas atuais de Sessões, Cron e Runtime reduziria o código inicial. Essas APIs incluem informações globais ou vínculos por diretório. A projeção precisa de autoridade por projeto antes de consultar qualquer fonte.
- Usar um endpoint de leitura por projeto centraliza a autorização e devolve apenas os campos do painel. As fontes canônicas continuam responsáveis pelos próprios registros. Esta é a abordagem proposta, consistente com E2.1.

## Autorização e recorte de dados

O painel usa a sessão autenticada da Web e o mesmo mecanismo de origem do app. O servidor deriva o operador do contexto autenticado. A listagem devolve somente IDs e rótulos cobertos pela permissão administrativa `view_assistant_project`, vinculada ao operador e ao UUID cadastrado. Essa permissão de leitura do painel tem validade, revogação e revisão de política no serviço que mantém o cadastro. O ID é um seletor. A autorização é revalidada nas consultas, inclusive em cada abertura de evidência. A captura de snapshot e o acesso a evidência detalhada exigem as permissões próprias dessas operações.

`GET /api/assistant/projects` lista os projetos observáveis. `GET /api/assistant/projects/{project_id}/overview` retorna o período escolhido, carimbo da consulta e fontes individuais. A janela inicial é o dia civil na zona do navegador, validada pelo servidor como zona IANA. O intervalo retornado é inclusivo no início e exclusivo no fim, em UTC. A lista de tarefas mostra as abertas e as concluídas no intervalo, paginadas com limite aplicado no servidor e ordenação por data de criação e ID. A chave de página é autenticada pelo servidor e fica vinculada ao projeto, período e operador. O servidor revalida o escopo em toda página.

Cada consulta verifica o operador e o projeto antes de ler as fontes. O usuário sem sessão recebe `401`. Um projeto inexistente ou inacessível recebe `404` com o mesmo corpo. Indisponibilidade da autoridade recebe `503`. A resposta e o `404` têm `Cache-Control: no-store`. Links de sessão, tarefa ou relatório são montados no servidor e exigem revalidação no destino. Identificadores internos, tokens, caminhos locais, logs brutos, prompts e mensagens ficam nos respectivos serviços.

Na topologia Docker, apenas o broker consulta o cadastro e atesta as exportações no namespace em que foram registradas. A Web autentica o navegador e consulta o broker pelo socket de runtime já protegido por UID. As respostas de consulta do cadastro contêm somente os IDs, rótulos ou revisões autorizados.

O broker revalida a autoridade na criação de sessão vinculada, nas consultas `assistant.*` e na admissão de turno nova (`turn.submit`) em sessão vinculada. A admissão resolve primeiro a chave de idempotência: uma chave já aceita devolve o turno original sem nova autorização. Uma chave nova exige `bind_runtime_project` vigente para o mesmo operador, projeto e revisão, com a mesma identidade de exportação gravada no vínculo, e recusa com `project_not_found`. A conferência e a gravação do turno ocorrem sob `runtime_project_guard`, como na criação, e uma revogação concorrente espera a admissão terminar.

A fronteira de leitura é a Web mais o UID do socket. A Web revalida `view_assistant_project` em cada leitura e em cada evento do WebSocket. Pelo socket, `session.get` e `subscribe` não consultam a autoridade e continuam entregando estado e eventos depois da revogação a quem tem o UID do broker. É uma decisão: esse UID também lê o `state.db` compartilhado, então revalidar no socket não estreitaria a leitura. O socket não devolve o caminho da exportação de sessão vinculada: `session.get` e `session.create_project` trazem `project_id` e `project_revision` com `requested_cwd`/`canonical_cwd` nulos. Cancelar, encerrar e aprovar também confiam no UID; cancelar e encerrar continuam disponíveis ao dono após a revogação.

O envelope de sucesso contém `schema_version: 1`, `project`, `period` (`from`, `until`, `time_zone`), `generated_at` e `sources`. Cada fonte apresenta `status`, `updated_at` anulável, `items` e `reason` opcional com código fixo. A fonte de tarefas pode ter `next_cursor`. Falha transitória de uma fonte retorna `200` com essa fonte `unavailable`, `items: []` e `reason: source_unavailable`; as demais ficam visíveis. Uma fonte pendente de integração usa `reason: source_not_integrated`. Revogação de acesso ao projeto durante a consulta descarta o envelope e devolve `404`. Indisponibilidade da autoridade durante a revalidação devolve `503`. Uma referência a evidência cuja permissão própria expirou sai da projeção e a abertura direta retorna `404`.

## Vínculo de sessões com o projeto

E2 é responsável pelo primeiro vínculo persistido de runtime, compartilhado com E4. A criação autenticada de sessão do runtime, pelo formulário existente, aceita selecionar projeto e revisão cadastrados. A Web autentica o operador e encaminha os seletores. O broker verifica a concessão administrativa `bind_runtime_project`, resolve a exportação autorizada e confirma sua identidade antes de gravar a sessão. A opção vinculada recusa `cwd` fornecido pelo cliente. A criação da sessão canônica grava em `state.db`, na mesma transação, `runtime_session_projects` com FK única para a sessão, UUID do projeto, operador, revisão e identidade da exportação. O vínculo fica imutável. Turnos da sessão herdam a mesma relação. As respostas ao navegador de sessão vinculada (`POST /api/runtime/sessions` e `GET /api/sessions/{id}`) trazem `project: {id, revision}` e `cwd`/`canonical_cwd` nulos. O caminho legado de criação conserva suas regras atuais. O painel permanece uma superfície de consulta; seu grant de leitura não autoriza vincular sessões.

O resumo do runtime indica sempre `coverage: bound_runtime_sessions_only`. O painel esclarece que o resumo abrange sessões vinculadas, sem consultar nem contar sessões legadas fora do projeto. Quando uma tarefa E4 referenciar um turno já visível, ela enriquece a mesma linha, identificada por `runtime_turn_id`.

## Fontes e apresentação

| Fonte | Dados apresentados | Condição de publicação |
| --- | --- | --- |
| Runtime e `TaskService` | Estado, responsável ou perfil, dependências, horários, aprovações, cancelamento em curso, uso conhecido e referências autorizadas | Somente tarefas ou turnos com vínculo persistido e validado para o projeto. A fila, o estado do turno e as aprovações vêm do runtime. |
| Auditorias persistidas | Última coleta, cobertura, resultado da política, achados agregados e referências permitidas | Somente `AuditRun` associado ao mesmo projeto. As provas existentes para exceções têm finalidade própria e ficam em sua superfície. |
| Cron | Próxima execução e histórico resumido | Somente agendamentos com vínculo explícito ao projeto. Cron global fica na tela atual. |

Cada fonte devolve `available`, `empty`, `partial` ou `unavailable` e o horário dos dados, quando conhecido. `empty` exige consulta autorizada bem-sucedida e sem registros. `partial` identifica cobertura ou campos incompletos em uma fonte consultada. Histórico insuficiente e cobertura incompleta aparecem como tais. O custo aparece como `unknown` na fatia inicial. Um valor poderá ser publicado quando houver fonte de uso ligada à tarefa, mantendo o total da sessão em sua tela própria.

O resumo contabiliza separadamente estado do trabalho e decisão da política de segurança. Uma auditoria concluída com achados aparece como coleta concluída e política reprovada. O backend limita tamanho e quantidade de resultados. A interface escapa rótulos e recebe do servidor somente referências à própria aplicação.

## Atualização e aceite

Ao carregar, voltar à aba ou restabelecer a rede, a página busca de novo o estado persistido. Uma requisição mais antiga fica invalidada quando o projeto ou período muda. A atualização periódica enquanto a página estiver visível usa GET e descarta respostas de escopos anteriores. Quando houver integração com eventos existentes, eles servem de sinal para atualizar, com a consulta persistida como fonte de recuperação.

O primeiro incremento implementa a permissão de leitura, o vínculo de projeto no ingresso do runtime e a projeção dos turnos autenticados que já tenham esse vínculo. As fontes de auditoria e Cron aparecem como `unavailable` com `source_not_integrated` até seus contratos estarem integrados. A fonte de auditoria depende de E1.5, de autorização de leitura e de dados reais. Os agendamentos legados permanecem na tela Cron e sua inclusão no painel depende de vínculo explícito persistido. A primeira versão útil inclui ao menos a fonte de runtime em operação. O [TaskService](2026-12-10-task-service-design.md) acrescenta as relações de dependência ao painel quando elas existirem.

Verificação com SQLite temporário e fixtures reais de dois projetos, inclusive requisições anônimas, seletores fora do escopo, restauração com dados antigos e reconsulta após revogação. Os fluxos da SPA devem confirmar estados vazios e parciais, recuperação de rede, troca rápida de projeto, teclado e abertura direta. A prova de entrega inclui a página rodando no navegador-alvo com uma fonte real e estados de indisponibilidade visíveis.
