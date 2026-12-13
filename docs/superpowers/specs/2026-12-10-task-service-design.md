# E4 — desenho do TaskService e da delegação controlada

Base `c88caea17594526f0c6250478772d9883ea94ecf`. A delegação inicial atende solicitações de análise estática local de um snapshot cadastrado. Um coordenador registra o objetivo e delega a execução ou análise a um filho com escopo definido. O operador consegue acompanhar evidências, dependências e cancelamento. [Especificação E4](2026-11-02-kairos-evolucao-v0.2.md#10-orquestração-multiagente) · [Plano mestre](../plans/2026-11-02-kairos-fase2-plano-mestre.md#e4-delegação-mínima-e-execução-controlada--prioridade-alta)

## Abordagens consideradas

- Uma fila de tarefas com executores próprios facilitaria implementar estados de alto nível. Ela duplicaria decisões do runtime sobre admissão, reexecução e inatividade.
- Um registro de tarefa ligado à execução canônica permite acompanhar trabalho, dependências e evidências mantendo admissão e cancelamento nos serviços atuais. Esta é a abordagem proposta. A persistência de auditorias precisa de `AuditRun`, prevista em E1.5.

## Dependências verificadas na base

- [RuntimeStore](../../../kairos_runtime/store.py) e [repositório do runtime](../../../kairos_state/repositories/runtime.py) persistem turnos, fila, leases, eventos e aprovações. A fila separa diretórios canônicos e uma sessão aceita um turno ativo. O estado dessas tabelas continua definindo o estado do turno.
- [Cadastro de autoridade de auditoria](../../../kairos_tools/audit_store.py) vincula UUID, catálogo, revisão, operador e concessões em SQLite separado. As provas e avaliações de exceções registram o resultado observado. Um ciclo durável de submissão, coleta, cancelamento e reinício ainda depende de [E1.5](../plans/2026-11-02-kairos-fase2-plano-mestre.md#e15-persistência-e-supervisão-de-auditorias).
- Uma sessão do runtime registra o diretório usado. Nome, `cwd`, catálogo ou SHA isoladamente não comprovam identidade de projeto nem permissão. Um vínculo explícito precisa sobreviver a reinício, revogação, migração e restore.

## Identidade, referências e persistência

`TaskRecord` associa uma identidade opaca a `principal_id`, `project_id`, `revision`, `kind`, perfil, backend, referência do grant ancestral, geração da autoridade, limites, `parent_task_id`, dependências, `idempotency_key` e `request_digest`. A chave é única para operador e projeto. O digest da solicitação cobre os seletores explícitos, o objetivo validado, papel, pai e dependências. O escopo efetivo, incluindo perfil, revisão e limites resolvidos pelo backend, recebe digest próprio e fica fixado na primeira admissão. A repetição primeiro verifica se o operador ainda pode observar o projeto, depois resolve a chave. Mesmo digest retorna a referência original sem renovar a autorização ou repetir a admissão. Outro digest retorna conflito; sem leitura vigente, a resposta é a mesma de uma referência inexistente.

| Tipo | Fonte canônica | Vínculo exigido |
| --- | --- | --- |
| `runtime` | `runtime_turns` | FK única para `runtime_turn_id`, com `session_id` correspondente ao turno. `audit_run_id` fica nulo. |
| `audit` | `AuditRun` persistido no banco de estado pela E1.5 | FK única para `audit_run_id`. `runtime_turn_id` e `session_id` ficam nulos. |

E4.1 implementa somente `runtime`, com referência única obrigatória a turno e sessão em `state.db`. Após E1.5, uma migração adicional pode acrescentar o tipo `audit`; o `CHECK` exige então exatamente uma fonte canônica. O cadastro administrativo segue como origem da identidade de projeto. O runtime usa o [vínculo de sessão definido em E2](2026-12-10-assistente-painel-e2-design.md#vínculo-de-sessões-com-o-projeto). A FK de turno e sessão confere a execução, e a admissão verifica que seu vínculo imutável corresponde ao operador, projeto e revisão da tarefa. As consultas usam autorização vigente.

Para aceitar o tipo `audit`, o desenho de E1.5 deve prever `AuditRun` canônico em `state.db`, com solicitação, escopo, estado, tempos, início e inatividade comprovados, cobertura, política e referências de resultado e erro. A captura e a coleta reaproveitam a autoridade e o auditor estático existentes. `audit_proofs` continua restrita ao fluxo de exceções. Provas antigas permanecem no histórico desse fluxo.

Usar FK composta por tarefa, operador e projeto na relação pai/filho e nas dependências. Na entrega inicial, filhos ficam na mesma revisão do pai, podem ter dependências somente entre irmãos e têm profundidade máxima de um nível. Um filho do runtime usa uma sessão própria, vinculada ao mesmo projeto no ingresso, com objetivo e contexto mínimo. O cenário inicial usa uma sessão de filho dedicada para a solicitação, criada pelo provisionamento autenticado canônico antes da admissão de seu turno. A API de provisionamento automático fica para uma entrega com idempotência própria.

A admissão do turno ou da coleta roda em uma operação de repositório com uma conexão de estado. Extrair o trecho transacional interno da admissão do runtime, mantendo `admit` como saída compatível para os caminhos legados. A operação para delegação abre `BEGIN IMMEDIATE`, verifica se o pai ainda aceita filhos e se o cancelamento começou, valida dependências e resolve a chave de tarefa. Na mesma transação, grava o turno ou a coleta inicial, o `TaskRecord` e as relações. A chave interna do runtime é derivada do ID de tarefa reservado nessa transação, e o `content_hash` continua calculado a partir do texto canônico enviado ao turno. O digest mais amplo fica em `TaskRecord`. Em caso de repetição, resolver a tarefa existente antecede qualquer nova admissão. O despachante enxerga apenas admissões confirmadas e revalida elegibilidade antes de iniciar. Uma falha antes do commit deixa tanto a fonte quanto a tarefa sem nova admissão.

## Admissão e autoridade

`TaskService` resolve o projeto, valida a relação com o pai e chama o serviço canônico de admissão. Submissão via Web parte de uma sessão autenticada e da ação de delegar aprovada no backend. O texto do modelo pode propor o objetivo. O servidor resolve perfil, destino, limites e concessão. A admissão de um filho usa as permissões comuns ao grant do pai e ao perfil selecionado, limitadas ao mesmo operador, projeto, revisão e menor prazo. Negação, vencimento, revogação e política atual continuam sendo avaliados pelo backend responsável pelo efeito.

Em E4.1, o cadastro de autoridade precisa emitir uma concessão administrativa própria, `admit_runtime_task`, escopada ao operador, projeto, revisão, perfil e prazo. A equipe operadora escolhe explicitamente o direito de delegar, com escopo e limites dentro dessa concessão. A tarefa `runtime` raiz grava o ID dessa concessão como autorização base e a geração vigente. Um filho só pode ser admitido se a concessão base do pai incluir o direito de delegar. Seu registro guarda o ID da concessão base usada pelo pai, a geração vigente e a interseção autorizada de perfil e limites do filho. Admissão e despacho de tarefas do runtime revalidam concessão, delegação quando aplicável, validade, revogação, geração, versão da política e vínculo persistido da sessão. Se qualquer confirmação falhar, o serviço recusa a admissão nova ou registra o bloqueio antes de despachar um turno já enfileirado. O vínculo de E2 identifica a sessão e a exportação; a geração da autorização pertence à admissão da tarefa e fica em `TaskRecord`.

O único perfil inicial de tarefa `runtime` em E4.1 é `read_only`, sobre a exportação atestada da revisão autorizada. Para despachar, o backend precisa comprovar esse perfil, o prazo da tarefa e o escopo configurado de ferramentas. Os limites efetivos do filho são a interseção com o pai, sempre sob o menor prazo. A concessão de vínculo de E2 e o grant de auditoria de E4.2 têm ações próprias.

E4.2 precisa de um adaptador interno de autoridade próprio para a coleta delegada. Seu grant ancestral é a concessão administrativa `delegate_snapshot_audit` registrada para o operador e o escopo do pai, distinta do grant de captura Web. A admissão guarda essa referência, a geração da autoridade e o prazo absoluto, calculado desde a aceitação e limitado pelo ancestral e pelo perfil. Na fila, prazo ou revogação são avaliados antes de qualquer despacho. Após o commit da execução e no despacho canônico, o adaptador solicita um grant delegado próprio, com unicidade por tarefa, adaptador e ação. A autoridade vincula o grant a operador, projeto, revisão, digest do escopo efetivo, prazo e ancestral. A captura revalida ambas as concessões, geração, validade e revogação. O executor recebe somente o contexto e resultado autorizados.

| Janela | Resultado canônico |
| --- | --- |
| Antes do commit em `state.db` | A transação reverte turno ou coleta, tarefa e relações. O serviço ainda não emitiu grant delegado. |
| Após o commit em estado enfileirado, antes de marcar início | O despachante pode admitir uma vez, se a concessão ancestral ainda estiver vigente. A emissão repetida devolve o mesmo grant, com o mesmo prazo. |
| Prazo, revogação ou geração inválida antes de liberar o snapshot | A autoridade recusa o efeito. A fonte registra o bloqueio de autorização ou de prazo com código sanitizado. |
| Intenção de início gravada e efeito incerto | O reconciliador trata a tentativa como incerta e impede novo despacho automático. |
| Revogação após liberar o snapshot | O executor interrompe no próximo ponto de controle, e a entrega do resultado revalida a autorização. A fonte registra o cancelamento após provar inatividade. |

Uma operação cujo backend careça de atestação de autoridade no ponto de uso permanece indisponível. O perfil estático inicial usa snapshot conferido, leitura local, contexto mínimo e referências de artefatos verificadas por tarefa/projeto. Relatórios e saídas são dados.

O runtime continua responsável pela fila de turnos. A auditoria controla sua coleta por `AuditRun`. Os serviços canônicos disputam a reserva global durável de trabalho pesado no despacho, depois de validar dependências. Em SQLite, a reserva vincula detentor, fonte e geração na mesma transação que protege a passagem ao início. Ela controla capacidade. Um pai registra os filhos antes de encerrar seu turno. Depois que o trabalho do pai termina e sua inatividade é confirmada, a reserva é liberada. O pai segue visível pela projeção da árvore, sem turno reaberto automaticamente. Aprovação, status e cancelamento não disputam a reserva.

Cada perfil declara prazo, escopo de recursos e limites que o backend consegue impor. Admissão recusa um perfil se faltar atestação do limite exigido. Uso apenas observado ou desconhecido fica explícito. O controle de pausa global recusa novas admissões, solicita cancelamento ao serviço canônico e preserva registro sanitizado dos resultados.

## Estados e dependências

| Estado observado na fonte | Estado da tarefa |
| --- | --- |
| Fila ou execução em preparação | `queued` |
| Execução ativa, reconciliação em andamento ou cancelamento solicitado com atividade possível | `running`, com indicador para a condição conhecida |
| Espera de aprovação persistida na fonte | `awaiting_approval` |
| Conclusão comprovada pela fonte e validações obrigatórias satisfeitas | `succeeded` |
| Falha final ou validação reprovada | `failed` |
| Prazo excedido confirmado pela fonte e execução inativa | `timed_out` |
| Cancelamento confirmado com inatividade | `cancelled` |
| Interrupção final com inatividade confirmada, ainda que o resultado do efeito seja incerto | `interrupted` |

O estado público é calculado na leitura. Um pai cuja fonte concluiu fica `running` com `awaiting_dependencies` enquanto um filho obrigatório ainda estiver ativo. A execução do runtime e as validações do turno são aceitas a partir do registro persistido do próprio runtime. `AuditRun` registra cobertura e decisão de política. Com todos inativos, um estado terminal do pai diferente de sucesso prevalece. Em pai concluído, dependência `interrupted` ou `audit_inconclusive` projeta `interrupted`; as demais falhas, cancelamento e prazo excedido projetam `failed` com a causa. `succeeded` exige as validações canônicas e os predicados declarados para as dependências. O painel mostra o estado canônico do pai e a causa da dependência.

| Coleta concluída | Estado do filho | Dependência no pai |
| --- | --- | --- |
| Cobertura integral e política aprovada | `succeeded` | Satisfaz coleta concluída e política aprovada. |
| Cobertura integral e política reprovada | `succeeded`, com reprovação no campo de política | Satisfaz coleta concluída. O predicado que exige política aprovada falha com `policy_rejected`. |
| Cobertura parcial ou política inconclusiva | `failed` com `audit_inconclusive` | Uma dependência obrigatória de auditoria fica inconclusiva. A evidência parcial continua disponível. |

`timed_out` exige motivo canônico da fonte e inatividade. Onde o runtime só comprova `interrupted`, esse é o estado final projetado.

## Cancelamento, reinício e migração

O comando de cancelar a árvore grava uma intenção idempotente em `task_cancel_requests`, com FK única para a tarefa e hora/operador, antes de solicitar cancelamento ao pai e aos filhos nos seus serviços canônicos. A tabela registra o pedido. `RuntimeStore` e `AuditRun` registram atividade e inatividade. A criação de novos filhos consulta a intenção na mesma transação de relações. Um reinício retoma a entrega da intenção aos alvos ainda ativos. `cancel_partial` no runtime mantém o indicador de cancelamento até reconciliação. A repetição relê a intenção e atua apenas em alvos cuja inatividade ainda não foi confirmada. Resultados já produzidos permanecem disponíveis conforme sua autorização.

Estado da árvore com a intenção de cancelamento gravada (E4.3):

| Situação dos membros | Estado da árvore |
| --- | --- |
| Algum membro ainda ativo na fonte | `running`, com `cancel_requested` (e `cancel_pending` se um turno despachado aguarda o runtime) |
| Pai terminou `failed`, `interrupted` ou `timed_out` | o estado do pai, mesmo com filhos cancelados |
| Pai terminou `cancelled` | `cancelled` |
| Pai `succeeded` e algum membro terminou cancelado na fonte depois da intenção | `cancelled` |
| Pai `succeeded` e nenhum membro cancelado depois da intenção | `succeeded` |

Sem intenção, vale o estado do pai. `cancel_tree` sobre uma árvore já terminal não grava a intenção e responde o estado terminal.

Na inicialização, perda do lease ou cancelamento parcial, o serviço canônico do detentor reconcilia fonte e reserva. Para o runtime, vale a confirmação de inatividade do backend observada pelo reconciliador existente e vinculada à geração. Para a auditoria, E1.5 precisa prever confirmação equivalente pelo coletor proprietário. Enquanto a atividade for incerta, o painel mostra `running` com `reconciling` e a reserva permanece indisponível. Após comprovar inatividade, a fonte encerra a execução como `interrupted` se o resultado é incerto e libera a reserva na geração do detentor. Cancelamento só se torna `cancelled` quando a fonte confirma cancelamento e inatividade. O serviço pode reapresentar uma solicitação de cancelamento, mas uma nova execução exige admissão deliberada.

Backups usam as APIs SQLite do projeto, em janela coordenada de quiescência entre os dois bancos. A abertura operacional compara a geração de autoridade registrada com uma âncora administrativa mantida fora do conjunto de backups. Antes de instalar uma restauração, troca-se a geração nessa âncora e faz-se o reset da autoridade, com remoção das concessões antigas. Qualquer diferença preserva a admissão fechada. A restauração mantém registros terminais como histórico restrito e reconcilia admissões da geração antiga como interrompidas após confirmar inatividade, sem retomá-las. A abertura posterior de histórico exige vínculo administrativo e permissão de leitura atuais. A restauração isolada de `state.db` também exige a troca de geração para impedir reabertura de chaves de submissões que aconteceram após a cópia. As FKs de execução ficam no banco de estado. O rollback operacional fecha a admissão e drena trabalho ativo antes da volta a uma versão compatível ou de uma restauração coordenada.

## Ordem de implementação e aceite

1. Entregar em E2 o vínculo administrativo de sessões de runtime por projeto, que já permite uma primeira projeção de leitura.
2. Entregar E4.1 somente para o tipo `runtime` com vínculo, relações e projeções. Validar FK, concorrência de submissão, transação revertida, dependência inconclusiva, migração e reabertura. O painel E2 pode consumir essas projeções quando disponíveis.
3. Aprovar e integrar `AuditRun` em E1.5 antes do tipo `audit` e de E4.2 a E4.4. Integrar a admissão e o executor local para o perfil estático, com prazo imposto, capacidade compartilhada e cancelamento confirmado. Testar revogação concorrente, dois produtores, reinício e isolamento dos resultados.
4. Demonstrar o percurso coordenador, coleta local e análise de resultados com um snapshot sintético autorizado. O cenário inclui coleta parcial, repetição de submissão, cancelamento e verificação de evidências persistidas.

A nota requer revisão independente e aprovação antes de código de `TaskService`, `TaskRecord` ou de suas migrações. A entrega de execução depende dos controles verificáveis no destino, incluindo as evidências de E0/E1 aplicáveis e a matriz do backend para o perfil inicial.
