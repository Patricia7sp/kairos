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

Criar `kairos_state/task_schema.py`, `kairos_state/repositories/tasks.py`, `kairos_integration/task_contract.py` e `kairos_integration/task_service.py`. Estender o trecho transacional do [repositório do runtime](../../../kairos_state/repositories/runtime.py). Registro de tarefa é único por turno e chave por operador e projeto. Toda tarefa aponta a sessão e turno de mesmo escopo. Dependências são de irmãos cuja admissão foi persistida.

- [ ] Testar mesma chave e mesmo digest, conflito de digest, tentativa de relação cruzada, segundo nível e falha de commit SQLite sem turno ou tarefa residual.
- [ ] Rodar RED. Implementar a transação compartilhada e usar a projeção de estados canônicos; testar reabertura e compatibilidade da migração.

## 2. Admissão de leitura e consulta

Estender `kairos_tools/authorization.py` para `admit_runtime_task` e integrar com `kairos_runtime/service.py` e o despachante. A concessão é do operador e escopo, válida na aceitação e revalidada antes de execução. A tarefa E4.1 é do tipo runtime. Escopo de ferramentas, prazo e perfil `read_only` precisam estar atestados pelo backend relevante. O painel enriquece o turno sem duplicar a linha.

- [ ] Testar revogação na fila, limites do perfil, tarefa pai e filho ativo ou inconclusivo e comportamento quando o backend não atesta o perfil.
- [ ] Rodar RED, implementar, repetir e validar os transportes e a matriz de escopos.

## Dependência para a delegação de auditoria

A implementação canônica do `AuditRun` em E1.5 e sua interface de autoridade devem ter aceite próprio no ambiente de destino antes de integrar a execução de auditoria em E4.2–E4.4. A projeção do runtime e o painel de leitura têm entregas verificáveis antes dessa integração.
