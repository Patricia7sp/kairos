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

`TaskRecord` associa uma identidade opaca a `principal_id`, `project_id`, `revision`, `kind`, perfil, backend, referência de autorização, limites, `parent_task_id`, dependências, `idempotency_key` e `request_digest`. A chave de idempotência é única para operador e projeto. O servidor calcula o digest canônico de destino/revisão, objetivo validado, papel, pai, dependências e limites. Repetir a mesma chave e digest retorna a referência original. Repetir a chave com outro digest retorna conflito. A consulta da referência verifica novamente o escopo, inclusive depois de revogação e reconexão.

| Tipo | Fonte canônica | Vínculo exigido |
| --- | --- | --- |
| `runtime` | `runtime_turns` | FK única para `runtime_turn_id`, com `session_id` correspondente ao turno. `audit_run_id` fica nulo. |
| `audit` | `AuditRun` persistido no banco de estado pela E1.5 | FK única para `audit_run_id`. `runtime_turn_id` e `session_id` ficam nulos. |

O `CHECK` do tipo exige exatamente uma fonte, no mesmo SQLite de estado. O cadastro administrativo segue como origem da identidade de projeto. O vínculo local observa UUID e revisão fornecidos pela autoridade ao admitir o trabalho e permanece imutável. As consultas verificam a autoridade vigente pelo serviço que possui o cadastro. A sessão de runtime vincula projeto no ingresso autorizado, e a FK de turno e sessão confere que se trata da mesma execução. Sessões antigas sem vínculo ficam nas suas telas, sem backfill por nome ou diretório.

E1.5 introduz `AuditRun` em `state.db`, com solicitação, escopo, estado, tempos, cobertura, política e referências de resultado e erro vinculadas à execução. A captura e a coleta usam a autoridade e o auditor estático existentes. `audit_proofs` continua restrita ao fluxo de exceções. A migração não converte provas antigas em execuções de auditoria ou tarefas.

Usar FK composta por tarefa, operador e projeto na relação pai/filho e nas dependências. Na entrega inicial, filhos ficam na mesma revisão do pai, podem ter dependências somente entre irmãos e têm profundidade máxima de um nível. Um filho do runtime usa uma sessão própria, vinculada ao mesmo projeto no ingresso, com objetivo e contexto mínimo. O cenário inicial usa uma sessão de filho dedicada para a solicitação, criada pelo provisionamento autenticado canônico antes da admissão de seu turno. A API de provisionamento automático fica para uma entrega com idempotência própria.

A admissão do turno ou da coleta roda em uma operação de repositório com uma conexão de estado. Extrair o trecho transacional interno da admissão do runtime, mantendo `admit` como saída compatível para os caminhos legados. A operação para delegação abre `BEGIN IMMEDIATE`, verifica se o pai ainda aceita filhos e se o cancelamento começou, valida dependências e resolve a chave de tarefa. Na mesma transação, grava o turno ou a coleta inicial, o `TaskRecord` e as relações. A chave interna do runtime é derivada do ID de tarefa reservado nessa transação, e o `content_hash` continua calculado a partir do texto canônico enviado ao turno. O digest mais amplo fica em `TaskRecord`. Em caso de repetição, resolver a tarefa existente antecede qualquer nova admissão. O despachante enxerga apenas admissões confirmadas e revalida elegibilidade antes de iniciar. Uma falha antes do commit deixa tanto a fonte quanto a tarefa sem nova admissão.

## Admissão e autoridade

`TaskService` resolve o projeto, valida a relação com o pai e chama o serviço canônico de admissão. Submissão via Web parte de uma sessão autenticada e da ação de delegar aprovada no backend. O texto do modelo pode propor o objetivo. O servidor resolve perfil, destino, limites e concessão. A admissão de um filho usa as permissões comuns ao grant do pai e ao perfil selecionado, limitadas ao mesmo operador, projeto, revisão e menor prazo. Negação, vencimento, revogação e política atual continuam sendo avaliados pelo backend responsável pelo efeito.

E4.2 precisa de um adaptador interno de autoridade próprio para a coleta delegada. Ele recebe somente uma referência de execução canônica já gravada. O operador vem do vínculo criado pela Web autenticada. Após confirmar essa referência e a permissão administrativa `delegate_snapshot_audit`, a autoridade emite um grant delegado distinto, persistido no cadastro e vinculado à tarefa, ao adaptador, à ação, ao operador, ao projeto, à revisão, ao digest e ao grant ancestral. Seu prazo é limitado pelo ancestral e pelo perfil. A liberação do snapshot revalida o grant delegado, o ancestral, as respectivas revogações e a época da política. A permissão de captura do adaptador Web existente permanece restrita a ele. Modelo, Web de terceiros e processo executor recebem somente o contexto e resultado autorizados, sem credenciais do cadastro ou material que possa ser reutilizado como concessão.

O banco de autoridade verifica a admissão antes da transação em `state.db` e confere novamente a execução registrada e o grant vigente ao liberar o snapshot. Um registro confirmado seguido de revogação fica visível como falha de autorização na fonte, com código sanitizado. Falha na transação de estado impede o despacho. Queda após gravar a intenção de iniciar a coleta e antes de comprovar o resultado deixa a fonte `interrupted` para reconciliação, sem despacho automático. Uma operação cujo backend careça de atestação de autoridade no ponto de uso permanece indisponível. O perfil estático inicial usa snapshot conferido, leitura local, contexto mínimo e referências de artefatos verificadas por tarefa/projeto. Relatórios e saídas são dados.

O runtime continua responsável pela fila de turnos. A auditoria controla a evolução de sua própria coleta por `AuditRun`. A admissão pesada usa uma reserva global durável em SQLite, compartilhada pelos produtores canônicos do escopo da E4, com geração do detentor e confirmação de inatividade antes de reutilização. A reserva controla capacidade, sem ordenar tarefas ou autorizar efeitos. A disputa é transacional e as retentativas de aquisição consultam novamente a fonte canônica. Um pai que espera pelo filho deixa a reserva disponível quando seu próprio trabalho pesado termina e a inatividade é confirmada. Quando não houver prova de que um detentor anterior parou, a capacidade permanece indisponível até reconciliação. Aprovação, status e cancelamento não disputam a reserva.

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
| Interrupção, efeito incerto ou execução perdida após a reconciliação | `interrupted` |

O estado público é calculado na leitura. Com um filho obrigatório ativo, a tarefa pai segue em acompanhamento e exibe a situação do filho. Quando todos estiverem inativos, prevalece um resultado terminal do pai diferente de sucesso. Para um pai concluído, uma dependência interrompida ou inconclusiva projeta `interrupted`. Uma dependência reprovada, cancelada ou com prazo excedido projeta `failed` com a causa. `succeeded` exige conclusão e validações confirmadas para o pai e todos os filhos obrigatórios. O painel mostra separadamente o estado canônico do pai e o motivo da dependência. Uma operação posterior de recuperação é uma nova admissão deliberada, sob autorização vigente.

Uma coleta canônica `completed` com cobertura integral pode aprovar ou reprovar política. `TaskService` carrega ambos, execução e decisão, com cobertura e links. Cobertura parcial projeta `failed` com `audit_inconclusive`, preservando evidência parcial. Uma política inconclusiva fica indicada no resultado e impede validar a dependência que exige conclusão de segurança. `timed_out` exige uma marca canônica da fonte e confirmação de inatividade. Onde o runtime atual fornece somente `interrupted`, esse é o estado projetado.

## Cancelamento, reinício e migração

O comando de cancelar a árvore grava uma intenção idempotente em `task_cancel_requests`, com FK única para a tarefa e hora/operador, antes de solicitar cancelamento ao pai e aos filhos nos seus serviços canônicos. A tabela registra o pedido. `RuntimeStore` e `AuditRun` registram atividade e inatividade. A criação de novos filhos consulta a intenção na mesma transação de relações. Um reinício retoma a entrega da intenção aos alvos ainda ativos. `cancel_partial` no runtime mantém o indicador de cancelamento até reconciliação. A repetição relê a intenção e atua apenas em alvos cuja inatividade ainda não foi confirmada. Resultados já produzidos permanecem disponíveis conforme sua autorização.

Na inicialização, os serviços canônicos retomam somente transições que conseguem comprovar. Uma operação de efeito em estado incerto é registrada para reconciliação e não é despachada novamente pelo TaskService. O reconciliador também confere a capacidade pesada e a vigência das admissões. Backups usam as APIs SQLite do projeto, com janela coordenada de quiescência entre os dois bancos. O reset da autoridade muda a época e remove concessões. A restauração preserva registros terminais como histórico restrito e reconcilia admissões antigas de época inválida como interrompidas na fonte, sem retomá-las. A abertura posterior de histórico exige vínculo administrativo e permissão de leitura atuais. FK de execução fica em `state.db`, preservada com o banco de estado. A migração acrescenta estruturas versionadas. O rollback operacional fecha a admissão e drena trabalho ativo antes de retornar uma versão compatível com o banco, ou restaurar cópias coordenadas quiescentes.

## Ordem de implementação e aceite

1. Fechar o desenho do vínculo por projeto e da execução canônica de `AuditRun` em E1.5. Confirmar os contratos de leitura e de restauração com SQLite real.
2. Entregar E4.1 com vínculo, relações e projeções. Validar FK, concorrência de submissão, transação revertida, dependência inconclusiva, migração e reabertura. O painel E2 pode consumir essas projeções quando disponíveis.
3. Integrar a admissão e o executor local para o perfil estático, com prazo imposto, capacidade compartilhada e cancelamento confirmado. Testar revogação concorrente, dois produtores, reinício e isolamento dos resultados.
4. Demonstrar o percurso coordenador, coleta local e análise de resultados com um snapshot sintético autorizado. O cenário inclui coleta parcial, repetição de submissão, cancelamento e verificação de evidências persistidas.

A nota requer revisão independente e aprovação antes de código de `TaskService`, `TaskRecord` ou de suas migrações. A entrega de execução depende dos controles verificáveis no destino, incluindo as evidências de E0/E1 aplicáveis e a matriz do backend para o perfil inicial.
