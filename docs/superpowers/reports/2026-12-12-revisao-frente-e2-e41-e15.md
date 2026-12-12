# Revisão independente da frente E2, E4.1 e E1.5 (snapshot `5eb036f`)

Revisão somente leitura da branch `docs/desenho-painel-delegacao` (sessão
Codex), base `c88caea`, feita em 12/12/2026 por um revisor que não escreveu o
código (Fable, `claude-agent/fable`). Os testes rodaram numa worktree descartável
com as versões do `uv.lock`; a worktree da sessão Codex não foi alterada. As
sondas ficaram em `~/.cache/kairos-orq-tmp/fable-codex/probes/` (fora do
repositório).

| Entrega | Veredito | Motivo |
| --- | --- | --- |
| E2, painel de leitura | Aprovar com ressalvas | O isolamento entre projetos resistiu a todas as sondas pela pilha real (socket, autoridade, SQLite). |
| E4.1, `TaskRecord` do tipo `runtime` | Aprovar com ressalvas | Admissão transacional e idempotência corretas; um turno de tarefa admitido não tem saída (latente). |
| E1.5, `AuditRun` | Reprovar até corrigir o achado 1 | A migração 15 quebra 9 testes de skills que passam na base. |

## Achados

1. **Bloqueante, E1.5.** `kairos_state/audit_schema.py:89` e `:132` (`ALTER TABLE
   audit_runs RENAME`) fazem o SQLite abrir o banco `temp` na conexão que migra.
   `kairos_state/repositories/skill_record_memo.py:82-88` exige uma única base
   anexada; com isso, o `RecordMemo` fica inelegível em toda conexão que criou ou
   migrou o banco. `PRAGMA database_list` devolve `['main']` até a versão 14 e
   `['main','temp']` da 15 em diante; uma conexão reaberta volta a `['main']`.
   Falham só na branch: `tests/test_skill_record_memo.py` (5),
   `tests/test_skill_record_memo_integration.py` (3) e
   `tests/test_skill_writer_benchmark_fixture.py` (1). Em produção o efeito é só de
   desempenho, porque o memo se desliga de forma segura.
2. **Média, E4.1.** Depois de `record_runtime_task`, o turno fica `queued/not_sent`
   para sempre: `submit` devolve `session_busy`, `cancel`/`end` devolvem
   `cancel_partial` e o `deadline` gravado nunca é aplicado
   (`kairos_state/repositories/runtime.py:373`,
   `kairos_runtime/service.py:274,767`). Hoje nenhum código de produção chama
   `record_runtime_task`. Precisa de cancelamento canônico de turno nunca
   despachado antes de habilitar a admissão.
3. **Média, E1.5.** `reset_restore_state` sempre cria `audit_state_installation`
   com `active=0` (`kairos_tools/audit_store.py:330-353`). Numa instalação que
   nunca provisionou, `provision()` passa a devolver `audit_restore_unverified`, e
   `AuditRecovery.prepare()` levanta `BlockingIOError` cru, porque a trava do
   coletor não existe (`:268-278`). Nenhum procedimento cobre esse estado.
4. **Média, E2.** O broker revalida a autoridade só na criação e nas consultas
   `assistant.*`. `_authorize` (`kairos_runtime/service.py:188-202`) confere só
   dispositivo e inode, e `export_identity` nunca mais é comparada. Com todos os
   grants revogados, a Web devolve 404, mas `turn.submit` direto no socket é
   aceito. A fronteira efetiva é o middleware da Web mais o UID do socket,
   coerente com o desenho; vale registrar explicitamente.
5. **Baixa, E2.** `cwd`/`canonical_cwd` do catálogo do broker chegam ao navegador
   em `POST /api/runtime/sessions` vinculada e em `GET /api/sessions/{id}`, embora
   o desenho diga que caminhos locais ficam nos serviços.
6. **Baixa, E2.** Revalidação a cada evento do WebSocket
   (`kairos_web/runtime_transport.py:31-36`, `server.py:1461-1465`): cada evento
   custa uma chamada ao broker com a trava exclusiva da autoridade. Com as 4 vagas
   ocupadas, o stream fecha com `1013` no meio.
7. **Baixa, SPA.** Uma falha inicial ao carregar a lista de projetos não se
   recupera (`views/assistant.js:169-173`): a função retorna antes de registrar
   `online`, `visibilitychange` e o timer.
8. **Baixa, SPA.** Um 404 causado por revogação aparece como erro de conexão, e o
   projeto continua no seletor. O `replaceChildren` a cada 30 s derruba o foco de
   um link da lista.
9. **Baixa, E1.5.** Uma queda entre publicar o selo e o commit é indistinguível
   de uma restauração e exige a recuperação completa, que apaga projetos e
   grants. É intencional (`tests/test_audit_restore.py:53`), mas pesada.
10. **Baixa, E1.5.** O worker de auditoria herda o ambiente inteiro e não tem
    `RLIMIT`. Não amplia privilégio: mesmo UID, sem `exec`, grant via stdin.

## Verificado sem ressalva

- Grant de captura ou de vínculo não lista projeto; seletor de outro projeto dá
  404; criação sem origem dá 403; payload misto dá 422; sessão legada não ganha
  vínculo (409); após revogação, overview, mensagens, turnos e criação dão 404;
  cursor, fuso e dia inválidos dão 422.
- A criação vinculada grava sob a trava exclusiva da autoridade
  (`kairos_runtime/store.py:79-88`).
- Migração de v11 com dados até v17, idempotente, `foreign_key_check` e
  `integrity_check` limpos; v14 com auditoria preservada.
- E4.1: `BEGIN IMMEDIATE`, reversão em falha de commit (FK adiada real), conflito
  de digest, profundidade e irmãos.
- E1.5: idempotência, cancelamento confirmado só após a saída do filho, morte do
  supervisor sem reexecução (processo real com `pidfd`), vaga única entre
  processos.

## Comandos

| Comando | Resultado |
| --- | --- |
| 10 arquivos de foco da frente | 85 passed, 3 subtests |
| `ruff check .` / `ruff format --check .` | limpos |
| `npm test --prefix web` | 230 passed |
| Suíte completa | 34 failed, 4697 passed, 21 skipped |

Das 34 falhas, 9 são o achado 1. Outras 22 (MCP, `test_runtime_host`,
`test_skill_publication_writers`, `test_workspace_tools`) falham igualmente na base
nesse ambiente. Para `test_skill_publication_writers`, a causa provável é o caminho
profundo da worktree de revisão (item FD-1, comprovado à parte); para as outras,
a causa não foi investigada. 3 falhas não foram comparadas com a base.

Não verificado: navegador real, containers separados, imagem Docker, CI e Sonar
da branch, `kairos backup` de ponta a ponta com banco v17.
