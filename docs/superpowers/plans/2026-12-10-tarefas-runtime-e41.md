# Plano de implementação das tarefas do runtime E4.1

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Objetivo.** Acrescentar tarefas de runtime por projeto com relações pai e filho e admissão controlada.

**Arquitetura.** `TaskService` usa o vínculo entregue por E2 e o repositório de runtime para guardar a admissão e suas referências na mesma transação. A entrega usa somente o backend de leitura com escopo e limites verificáveis. Python 3.11 e SQLite.

**Desenho.** [E4.1](../specs/2026-12-10-task-service-design.md).

## Foco da revisão

- Repetição após revogação permite consulta quando houver grant de leitura vigente, sem despacho.
- Casos de dependência inconclusiva e cruzamento de projeto ficam explícitos.
- Recuperação de trabalho incerto não repete efeito.

## 1. Persistência e idempotência

Criar `kairos_state/runtime_task_schema.py` e `kairos_integration/task_contract.py`. Estender o trecho transacional do [repositório do runtime](../../../kairos_state/repositories/runtime.py). Registro de tarefa é único por turno e chave por operador e projeto. Toda tarefa aponta a sessão e turno de mesmo escopo. Dependências são de irmãos cuja admissão foi persistida.

- [x] Testar mesma chave e mesmo digest, conflito de digest, tentativa de relação cruzada, segundo nível e falhas na gravação e no commit SQLite sem turno ou tarefa residual.
- [x] Implementar a transação compartilhada e projetar a relação sobre o estado canônico; testar reabertura e compatibilidade da migração 12 → 13.

## 2. Admissão de leitura e consulta

Criar `kairos_integration/task_service.py`, estender `kairos_tools/authorization.py` para `admit_runtime_task` e integrar com `kairos_runtime/service.py` e o despachante. A concessão é do operador e escopo, válida na aceitação e revalidada antes de execução. A tarefa E4.1 é do tipo runtime. Escopo de ferramentas, prazo e perfil `read_only` precisam estar atestados pelo backend relevante.

- [ ] Testar revogação na fila, limites do perfil, tarefa pai e filho ativo ou inconclusivo e comportamento quando o backend não atesta o perfil.
- [ ] Rodar RED, implementar, repetir e validar os transportes e a matriz de escopos.
- [x] Enriquecer o turno no painel. A fila e a recuperação legadas impedem o despacho de tarefas até existir executor com atestação. Nenhum endpoint de submissão de tarefas está habilitado.

- [x] Dar saída canônica ao turno de tarefa nunca despachado. `cancel` (e `end`, que cancela os turnos da sessão) termina um turno `queued/not_sent` sem lease, fila nem evento de despacho em `cancelled`, sem contato com o runtime, e libera a sessão. O prazo do `TaskRecord` é aplicado antes de qualquer despacho, na submissão da mesma sessão e na recuperação, com terminal `failed` e evento `task_blocked` de código `deadline_exceeded`. `RuntimeStore.settle_undispatched_task` é o único escritor; não há fila nem terminalidade própria da tarefa. O despachante futuro precisa chamar a mesma operação antes de despachar. Enquanto não houver despachante nem varredura periódica, um prazo vencido só é aplicado no próximo acesso à sessão ou na recuperação. Testes em `tests/test_runtime_tasks.py`.

O repositório persiste relações de uma tarefa já autorizada. A integração com o serviço de autoridade está pendente. O backend Docker atual fornece isolamento de leitura para sessões vinculadas, mas ainda precisa atestar o prazo absoluto e o escopo de ferramentas de cada tarefa para habilitar a admissão e o despacho.

## Dependência para a delegação de auditoria

A implementação canônica do `AuditRun` em E1.5 e sua interface de autoridade devem ter aceite próprio no ambiente de destino antes de integrar a execução de auditoria em E4.2–E4.4. A projeção do runtime e o painel de leitura têm entregas verificáveis antes dessa integração.
