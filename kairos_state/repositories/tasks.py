"""Admissão de um filho de coleta: tarefa, AuditRun e relações numa transação só."""

from __future__ import annotations

import json
import time
from pathlib import Path
from typing import TYPE_CHECKING

from kairos_state.audit_guard import AuditStateGuard
from kairos_state.repositories.audits import AuditRunRepository

if TYPE_CHECKING:
    from kairos_integration.task_contract import AuditTask, AuditTaskRequest, TaskReference
    from kairos_integration.task_scope import TaskProfile
    from kairos_tools.authorization import DelegationAncestor

__all__ = ["TaskRepository"]

#: Estados do turno do pai em que ainda cabe admitir filhos. `cancelling` e os
#: terminais recusam: nenhum filho depois de iniciado o cancelamento do pai.
_PARENT_ACTIVE = frozenset({"queued", "starting", "running", "waiting_approval"})


def _denied(code: str):
    from kairos_integration.task_scope import DelegationDenied

    return DelegationDenied(code)


class TaskRepository:
    def __init__(self, db_path: Path, anchor: Path, authority_home: Path):
        self._state = AuditStateGuard(db_path, anchor, authority_home)

    def _task(self, db, row, depends_on=None) -> AuditTask:
        from kairos_integration.task_contract import AuditTask
        from kairos_integration.task_scope import TaskScope

        if depends_on is None:
            depends_on = tuple(
                sorted(
                    dependency[0]
                    for dependency in db.execute(
                        "SELECT depends_on FROM runtime_task_dependencies WHERE task_id=?",
                        (row["id"],),
                    )
                )
            )
        return AuditTask(
            row["id"],
            row["audit_run_id"],
            row["parent_id"],
            depends_on,
            row["deadline"],
            row["authority_generation"],
            row["scope_digest"],
            TaskScope.from_json(row["scope_json"]),
        )

    @staticmethod
    def _previous(db, request: AuditTaskRequest):
        previous = db.execute(
            "SELECT * FROM runtime_tasks WHERE principal_id=? AND project_id=? AND idempotency_key=?",
            (request.principal, request.project, request.idempotency_key),
        ).fetchone()
        if previous is not None and (
            previous["kind"] != "audit" or previous["request_digest"] != request.digest()
        ):
            from kairos_state.repositories.audits import AuditRequestConflict

            raise AuditRequestConflict()
        return previous

    def existing(self, request: AuditTaskRequest) -> AuditTask | None:
        with self._state.connection() as db:
            previous = self._previous(db, request)
            return None if previous is None else self._task(db, previous)

    def audit_task(self, task_id: str, principal: str):
        """Tarefa de coleta com sua AuditRun; outro operador recebe o mesmo que inexistente."""
        with self._state.connection() as db:
            row = db.execute(
                "SELECT t.*,r.execution_state,r.policy_outcome,r.result_json,r.error_code,"
                "r.scope_digest AS snapshot_digest,r.project AS run_project,"
                "r.revision AS run_revision,r.principal AS run_principal "
                "FROM runtime_tasks t JOIN audit_runs r ON r.id=t.audit_run_id "
                "WHERE t.id=? AND t.principal_id=? AND t.kind='audit'",
                (task_id, principal),
            ).fetchone()
            if row is None or (row["run_principal"], row["run_project"], row["run_revision"]) != (
                row["principal_id"],
                row["project_id"],
                row["revision"],
            ):
                raise _denied("reference_denied")
            return row

    def child_references(self, row) -> tuple[str, tuple[TaskReference, ...]]:
        """Referências do contexto, conferidas de novo contra o projeto da tarefa."""
        import json

        from kairos_integration.task_contract import REFERENCE_KINDS, TaskReference

        context = json.loads(row["context_json"])
        references = tuple(TaskReference(kind, ident) for kind, ident in context["references"])
        scope = _Scope(row["principal_id"], row["project_id"], row["revision"], row["parent_id"])
        with self._state.connection() as db:
            for reference in references:
                _check_reference(db, scope, reference, REFERENCE_KINDS)
        return context["objective"], references

    def correlation(self, task_id: str, principal: str, project: str):
        """(sessão, tarefa, pai) gravados para o evento; ``None`` se não for do operador."""
        with self._state.connection() as db:
            row = db.execute(
                "SELECT t.id,t.parent_id,COALESCE(t.session_id,p.session_id) AS session_id "
                "FROM runtime_tasks t LEFT JOIN runtime_tasks p ON p.id=t.parent_id "
                "WHERE t.id=? AND t.principal_id=? AND t.project_id=?",
                (task_id, principal, project),
            ).fetchone()
        if row is None or row["session_id"] is None:
            return None
        return row["session_id"], row["id"], row["parent_id"]

    def admit_audit_child(
        self,
        request: AuditTaskRequest,
        *,
        ancestor: DelegationAncestor,
        profile: TaskProfile,
        task_id: str,
        run_id: str,
        snapshot_digest: str,
        collector: tuple[int, int],
    ) -> tuple[AuditTask, bool]:
        """Valida pai, irmãos, referências e escopo, e grava tudo ou nada."""
        from kairos_integration.task_scope import TaskScope, delegate_scope

        with self._state.connection(write=True) as db:
            previous = self._previous(db, request)
            if previous is not None:
                return self._task(db, previous), False
            now = time.time()
            _require_open(db)
            parent = self._parent(db, request, now)
            self._check_dependencies(db, request)
            self._check_references(db, request)
            scope = delegate_scope(
                TaskScope.from_json(parent["scope_json"]),
                profile,
                project=request.project,
                revision=request.revision,
                tools=request.tools,
                destinations=request.destinations,
                limits=dict(request.limits),
            )
            self._check_budget(db, parent, request.parent_id, scope)
            deadline = min(parent["deadline"], ancestor.expires, now + profile.max_duration)
            if deadline <= now:
                raise _denied("deadline_exceeded")
            AuditRunRepository.insert_running(
                db,
                run_id=run_id,
                principal=request.principal,
                project=request.project,
                revision=request.revision,
                profile=profile.name,
                key=f"task:{task_id}",
                scope_digest=snapshot_digest,
                collector=collector,
            )
            context = {
                "objective": request.objective,
                "references": [[item.kind, item.id] for item in request.references],
            }
            db.execute(
                "INSERT INTO runtime_tasks(id,kind,audit_run_id,principal_id,project_id,revision,"
                "parent_id,idempotency_key,request_digest,grant_ref,authority_generation,deadline,"
                "can_delegate,scope_json,scope_digest,context_json) "
                "VALUES (?,'audit',?,?,?,?,?,?,?,?,?,?,0,?,?,?)",
                (
                    task_id,
                    run_id,
                    request.principal,
                    request.project,
                    request.revision,
                    request.parent_id,
                    request.idempotency_key,
                    request.digest(),
                    ancestor.ref,
                    ancestor.generation,
                    deadline,
                    scope.to_json(),
                    scope.digest(),
                    json.dumps(context, ensure_ascii=False),
                ),
            )
            dependencies = tuple(sorted(set(request.depends_on)))
            db.executemany(
                "INSERT INTO runtime_task_dependencies(task_id,depends_on,parent_id) VALUES (?,?,?)",
                ((task_id, dependency, request.parent_id) for dependency in dependencies),
            )
            row = db.execute("SELECT * FROM runtime_tasks WHERE id=?", (task_id,)).fetchone()
            return self._task(db, row, dependencies), True

    def tree(self, root_id: str, principal: str):
        """Raiz do operador e seus filhos, com o estado das fontes e a intenção."""
        with self._state.connection() as db:
            root = db.execute(
                "SELECT id FROM runtime_tasks WHERE id=? AND principal_id=? AND parent_id IS NULL",
                (root_id, principal),
            ).fetchone()
            if root is None:
                raise _denied("reference_denied")
            members = db.execute(
                "SELECT t.id,t.kind,t.turn_id,t.session_id,t.audit_run_id,"
                "u.state AS turn_state,u.updated_at AS turn_updated_at,"
                "r.execution_state AS run_state,r.cancel_requested_at "
                "FROM runtime_tasks t LEFT JOIN runtime_turns u ON u.id=t.turn_id "
                "LEFT JOIN audit_runs r ON r.id=t.audit_run_id "
                "WHERE t.id=? OR t.parent_id=? ORDER BY t.rowid",
                (root_id, root_id),
            ).fetchall()
            intent = db.execute(
                "SELECT requested_at FROM task_cancel_requests WHERE task_id=?", (root_id,)
            ).fetchone()
            return [dict(row) for row in members], (None if intent is None else intent[0])

    def admission_control(self):
        with self._state.connection() as db:
            return dict(db.execute("SELECT * FROM task_admission_control").fetchone())

    def set_admission_control(self, *, paused: bool, operator: str, reason: str):
        """Interruptor durável de admissões; a trilha guarda autor, hora e motivo."""
        with self._state.connection(write=True) as db:
            db.execute(
                "UPDATE task_admission_control SET paused=?,changed_by=?,changed_at=?,reason=? "
                "WHERE singleton=1",
                (int(paused), operator, time.time(), reason),
            )
            return dict(db.execute("SELECT * FROM task_admission_control").fetchone())

    def active_roots(self) -> list[tuple[str, str]]:
        """Raízes com algum membro sem estado terminal na fonte."""
        with self._state.connection() as db:
            return [
                (row[0], row[1])
                for row in db.execute(
                    "SELECT DISTINCT root.id,root.principal_id FROM runtime_tasks root "
                    "JOIN runtime_tasks t ON t.id=root.id OR t.parent_id=root.id "
                    "LEFT JOIN runtime_turns u ON u.id=t.turn_id "
                    "LEFT JOIN audit_runs r ON r.id=t.audit_run_id "
                    "WHERE root.parent_id IS NULL AND ("
                    "(t.kind='runtime' AND u.state NOT IN "
                    "('completed','failed','cancelled','interrupted')) "
                    "OR (t.kind='audit' AND r.execution_state='running'))"
                )
            ]

    def precheck_parent(self, request: AuditTaskRequest) -> None:
        """Leitura antecipada do pai: recusa definitiva antes de disputar a capacidade.

        A checagem que vale é a da transação de admissão.
        """
        with self._state.connection() as db:
            _require_open(db)
            self._parent(db, request, time.time())

    def conclusion_snapshot(self, root_id: str, principal: str):
        """Pai e filhos de coleta numa única transação de leitura.

        O pai traz o estado do turno; cada filho, o registro terminal da
        coleta, conferido contra operador, projeto e revisão da tarefa.
        """
        with self._state.connection() as db:
            root = db.execute(
                "SELECT t.id,t.principal_id,t.project_id,t.revision,u.state AS turn_state "
                "FROM runtime_tasks t JOIN runtime_turns u ON u.id=t.turn_id "
                "WHERE t.id=? AND t.principal_id=? AND t.parent_id IS NULL",
                (root_id, principal),
            ).fetchone()
            if root is None:
                raise _denied("reference_denied")
            children = db.execute(
                "SELECT t.id,r.id AS run_id,r.execution_state,r.policy_outcome,r.result_json,"
                "r.error_code,(r.principal,r.project,r.revision)=(t.principal_id,t.project_id,"
                "t.revision) AS bound FROM runtime_tasks t JOIN audit_runs r ON r.id=t.audit_run_id "
                "WHERE t.parent_id=? AND t.kind='audit' ORDER BY t.rowid",
                (root_id,),
            ).fetchall()
            return dict(root), [dict(child) for child in children]

    def record_cancel(self, root_id: str, principal: str) -> None:
        """Intenção idempotente, gravada antes de pedir o cancelamento às fontes."""
        with self._state.connection(write=True) as db:
            db.execute(
                "INSERT OR IGNORE INTO task_cancel_requests(task_id,principal_id,requested_at) "
                "SELECT id,principal_id,? FROM runtime_tasks "
                "WHERE id=? AND principal_id=? AND parent_id IS NULL",
                (time.time(), root_id, principal),
            )

    def cancel_intents(self, principal: str) -> list[str]:
        with self._state.connection() as db:
            return [
                row[0]
                for row in db.execute(
                    "SELECT task_id FROM task_cancel_requests WHERE principal_id=? "
                    "ORDER BY requested_at",
                    (principal,),
                )
            ]

    @staticmethod
    def _parent(db, request: AuditTaskRequest, now: float):
        parent = db.execute(
            "SELECT p.*,t.state AS turn_state FROM runtime_tasks p "
            "LEFT JOIN runtime_turns t ON t.id=p.turn_id "
            "WHERE p.id=? AND p.principal_id=? AND p.project_id=? AND p.revision=?",
            (request.parent_id, request.principal, request.project, request.revision),
        ).fetchone()
        if parent is None:
            raise _denied("parent_unavailable")
        if parent["parent_id"] is not None or parent["kind"] != "runtime":
            raise _denied("recursive_delegation")
        if not parent["can_delegate"]:
            raise _denied("delegation_not_granted")
        cancelling = db.execute(
            "SELECT 1 FROM task_cancel_requests WHERE task_id=?", (parent["id"],)
        ).fetchone()
        if cancelling is not None or parent["turn_state"] == "cancelling":
            raise _denied("parent_cancelling")
        if parent["turn_state"] not in _PARENT_ACTIVE or parent["scope_json"] is None:
            raise _denied("parent_unavailable")
        if parent["deadline"] <= now:
            raise _denied("deadline_exceeded")
        return parent

    @staticmethod
    def _check_budget(db, parent, parent_id: str, scope) -> None:
        """Orçamento explícito do pai, contado sobre todos os filhos já admitidos."""
        from kairos_integration.task_scope import TaskScope

        limits = TaskScope.from_json(parent["scope_json"]).limits
        if "budget_children" not in limits or "budget_heavy_seconds" not in limits:
            raise _denied("budget_unavailable")
        children, seconds = db.execute(
            "SELECT COUNT(*),COALESCE(SUM(json_extract(scope_json,'$.limits.timeout_seconds')),0) "
            "FROM runtime_tasks WHERE parent_id=?",
            (parent_id,),
        ).fetchone()
        if (
            children + 1 > limits["budget_children"]
            or seconds + scope.limits["timeout_seconds"] > limits["budget_heavy_seconds"]
        ):
            raise _denied("budget_exhausted")

    @staticmethod
    def _check_dependencies(db, request: AuditTaskRequest) -> None:
        for dependency in request.depends_on:
            sibling = db.execute(
                "SELECT 1 FROM runtime_tasks WHERE id=? AND parent_id=?",
                (dependency, request.parent_id),
            ).fetchone()
            if sibling is None:
                raise _denied("dependency_denied")

    @staticmethod
    def _check_references(db, request: AuditTaskRequest) -> None:
        from kairos_integration.task_contract import REFERENCE_KINDS

        for reference in request.references:
            _check_reference(db, request, reference, REFERENCE_KINDS)


def _require_open(db) -> None:
    """Kill switch: nenhuma admissão nova de tarefa enquanto pausado."""
    if db.execute("SELECT 1 FROM task_admission_control WHERE singleton=1 AND paused=1").fetchone():
        raise _denied("admissions_paused")


class _Scope:
    __slots__ = ("parent_id", "principal", "project", "revision")

    def __init__(self, principal, project, revision, parent_id):
        self.principal, self.project, self.revision = principal, project, revision
        self.parent_id = parent_id


def _check_reference(db, request, reference: TaskReference, kinds) -> None:
    if reference.kind == "credential":
        raise _denied("credential_denied")
    if reference.kind not in kinds or type(reference.id) is not str:
        raise _denied("reference_denied")
    if reference.kind == "task":
        # Mesma regra das dependências: só as irmãs e o próprio pai.
        row = db.execute(
            "SELECT 1 FROM runtime_tasks WHERE id=? AND principal_id=? AND project_id=? "
            "AND revision=? AND (id=? OR parent_id=?)",
            (
                reference.id,
                request.principal,
                request.project,
                request.revision,
                request.parent_id,
                request.parent_id,
            ),
        ).fetchone()
    else:
        # Só a coleta de uma tarefa irmã: o pai é do runtime e não tem coleta.
        row = db.execute(
            "SELECT 1 FROM audit_runs r JOIN runtime_tasks t ON t.audit_run_id=r.id "
            "WHERE r.id=? AND r.principal=? AND r.project=? AND r.revision=? AND t.parent_id=?",
            (
                reference.id,
                request.principal,
                request.project,
                request.revision,
                request.parent_id,
            ),
        ).fetchone()
    if row is None:
        raise _denied("reference_denied")
