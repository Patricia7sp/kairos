"""Cenário real de delegação: autoridade, exportação, state.db selado e pai do runtime."""

from __future__ import annotations

import time
from contextlib import closing
from dataclasses import dataclass
from pathlib import Path
from uuid import uuid4

from runtime_support import capabilities
from test_audit_service import inline_audit_service, make_audit_setup

from kairos_integration.task_contract import (
    AuditTaskRequest,
    RuntimeTaskGrant,
    RuntimeTaskRequest,
)
from kairos_integration.task_scope import TaskScope, snapshot_destination
from kairos_integration.task_service import TaskService
from kairos_runtime import RuntimeSession
from kairos_state import connect
from kairos_state.repositories.runtime import RuntimeRepository
from kairos_tools.authorization import DELEGATE_SNAPSHOT_AUDIT, AuditAuthority, RuntimeProject

PRINCIPAL = "web:operador"
PARENT_TOOLS = frozenset({"read_file", "snapshot_capture", "static_detectors"})


@dataclass
class Delegation:
    authority: AuditAuthority
    selectors: dict
    state: Path
    anchor: Path
    ancestor: str
    parent: object
    service: TaskService
    tmp_path: Path

    @property
    def project(self) -> str:
        return self.selectors["project"]

    @property
    def revision(self) -> str:
        return self.selectors["revision"]

    def request(self, key=None, **fields) -> AuditTaskRequest:
        values = {
            "principal": PRINCIPAL,
            "project": self.project,
            "revision": self.revision,
            "parent_id": self.parent.id,
            "idempotency_key": key or str(uuid4()),
            "objective": "Audite o snapshot autorizado e devolva o relatório estruturado.",
        }
        return AuditTaskRequest(**(values | fields))

    def delegate(self, key=None, *, ancestor=None, **fields):
        return self.service.delegate_audit(
            self.request(key, **fields), ancestor_grant=ancestor or self.ancestor
        )

    def db(self):
        return closing(connect(self.state))

    def count(self, table: str) -> int:
        with self.db() as db:
            return db.execute(f"SELECT COUNT(*) FROM {table}").fetchone()[0]  # noqa: S608 - tabela fixa do teste

    def delegated_grants(self) -> list:
        with self.authority.connection() as db:
            if not db.execute(
                "SELECT 1 FROM sqlite_schema WHERE name='delegated_grants'"
            ).fetchone():
                return []
            return [dict(row) for row in db.execute("SELECT * FROM delegated_grants")]

    def runtime_task(
        self,
        session_id: str,
        key: str,
        *,
        parent=None,
        scope=None,
        delegate=True,
        bare=False,
        deadline=None,
    ):
        with self.db() as db:
            return RuntimeRepository(db).record_runtime_task(
                RuntimeTaskRequest(
                    PRINCIPAL, self.project, self.revision, session_id, key, "Coordene", parent
                ),
                RuntimeTaskGrant(
                    "admin-runtime-grant",
                    "generation",
                    deadline if deadline is not None else time.time() + 300,
                    delegate,
                    None
                    if bare
                    else scope
                    if scope is not None
                    else parent_scope(self.project, self.revision),
                ),
            )

    def legacy_runtime_child(
        self, session_id: str, key: str, parent_id: str, *, can_delegate: bool = False
    ):
        """Filho runtime gravado como a versão anterior gravava.

        A admissão atual recusa todo filho runtime (o Codex não impõe os
        limites do perfil); os testes de recursão e profundidade precisam
        de um filho que exista no estado.
        """
        from types import SimpleNamespace

        with self.db() as db:
            turn = RuntimeRepository(db).admit(session_id, f"task:{key}", "filho legado")
            with db:
                db.execute(
                    "INSERT INTO runtime_tasks(id,turn_id,session_id,principal_id,project_id,"
                    "revision,parent_id,idempotency_key,request_digest,grant_ref,"
                    "authority_generation,deadline,can_delegate,scope_json,scope_digest) "
                    "SELECT ?,?,?,principal_id,project_id,revision,id,?,?,grant_ref,"
                    "authority_generation,deadline,?,scope_json,scope_digest "
                    "FROM runtime_tasks WHERE id=?",
                    (key, turn, session_id, key, "c" * 64, int(can_delegate), parent_id),
                )
        return SimpleNamespace(id=key, turn_id=turn)

    def set_turn_state(self, task, state: str) -> None:
        with self.db() as db, db:
            db.execute("UPDATE runtime_turns SET state=? WHERE id=?", (state, task.turn_id))


#: Orçamento explícito do pai nos cenários de teste; o valor padrão de
#: produção é decisão pendente, e pai sem orçamento não delega.
TEST_BUDGET = {"budget_children": 32, "budget_heavy_seconds": 32 * 600}


def parent_scope(project, revision, *, tools=PARENT_TOOLS, limits=None, budget=True) -> TaskScope:
    base = limits if limits is not None else {"timeout_seconds": 120}
    return TaskScope(
        "read_only",
        tools,
        {snapshot_destination(project, revision)},
        (TEST_BUDGET | base) if budget else base,
    )


SESSIONS = ("parent", "runtime-child", "runtime-grandchild", "spare")


def make_delegation(tmp_path: Path, *, parent_limits=None) -> Delegation:
    tmp_path.mkdir(parents=True, exist_ok=True)
    authority, selectors, state = make_audit_setup(tmp_path)
    anchor = authority.home.parent / "admin"
    ancestor = authority.grant(
        PRINCIPAL,
        selectors["project"],
        selectors["revision"],
        expires=int(time.time()) + 120,
        action=DELEGATE_SNAPSHOT_AUDIT,
    )
    root = tmp_path / "runtime-root"
    root.mkdir()
    stat = root.stat()
    bound = RuntimeProject(
        PRINCIPAL,
        selectors["project"],
        selectors["revision"],
        str(root),
        stat.st_dev,
        stat.st_ino,
        "identity",
    )
    with closing(connect(state)) as db:
        repo = RuntimeRepository(db)
        for session in SESSIONS:
            repo.create_session(
                RuntimeSession(session, "codex", str(root), "read_only"),
                "web",
                allowed_directories=(str(root),),
                project=bound,
            )
            repo.bind_thread(session, f"thread-{session}", capabilities("text"))
    service = TaskService(
        authority, state, anchor=anchor, audit=inline_audit_service(authority, state, anchor=anchor)
    )
    setup = Delegation(authority, selectors, state, anchor, ancestor, None, service, tmp_path)
    setup.parent = setup.runtime_task(
        "parent",
        "parent-key",
        scope=parent_scope(selectors["project"], selectors["revision"], limits=parent_limits),
    )
    return setup
