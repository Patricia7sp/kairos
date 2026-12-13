"""Migração das tarefas para duas fontes canônicas: turno do runtime ou AuditRun."""

import sqlite3
import time
from contextlib import closing
from types import SimpleNamespace

import pytest
from runtime_support import capabilities

from kairos_runtime import RuntimeSession
from kairos_state import SCHEMA_VERSION, connect, migrate, read_schema_version
from kairos_state.migrations import canonical_fingerprint
from kairos_state.repositories.runtime import RuntimeRepository
from kairos_tools.authorization import RuntimeProject

OWNER = "web:operador"
PROJECT = "8203afb2-6951-4892-89c7-adb7d963ad81"
REVISION = "a" * 40
AUDIT_VERSION = 17


def _bound(root):
    stat = root.stat()
    return RuntimeProject(OWNER, PROJECT, REVISION, str(root), stat.st_dev, stat.st_ino, "id")


def _audit_row(db, run_id, *, project=PROJECT, revision=REVISION, state="completed"):
    db.create_function("kairos_audit_writer", 0, lambda: 1)
    now = time.time()
    finished = state != "running"
    db.execute(
        """INSERT INTO audit_runs (id,principal,project,revision,profile,idempotency_key,
        scope_digest,started_at,ended_at,execution_state,policy_outcome,result_json,
        collector_device,collector_inode) VALUES (?,?,?,?,'snapshot_static',?,?,?,?,?,?,?,1,2)""",
        (
            run_id,
            OWNER,
            project,
            revision,
            "key-" + run_id,
            "f" * 64,
            now,
            now if finished else None,
            state,
            "pass" if finished else "unknown",
            "{}" if finished else None,
        ),
    )


@pytest.fixture
def legacy_db(tmp_path):
    """Banco na última versão anterior, com tarefas, dependência e auditoria reais."""
    root = tmp_path / "export"
    root.mkdir()
    with closing(connect(tmp_path / "state.db")) as db:
        migrate(db, target=AUDIT_VERSION)
        repo = RuntimeRepository(db)
        for session in ("parent", "child", "sibling"):
            repo.create_session(
                RuntimeSession(session, "codex", str(root), "read_only"),
                "web",
                allowed_directories=(str(root),),
                project=_bound(root),
            )
            repo.bind_thread(session, f"thread-{session}", capabilities("text"))

        # Linhas no formato da v17, gravadas como a versão anterior gravava.
        def admit(session, key, parent=None, depends_on=()):
            turn = repo.admit(session, f"task:{key}", "objetivo")
            db.execute(
                "INSERT INTO runtime_tasks(id,turn_id,session_id,principal_id,project_id,revision,"
                "parent_id,idempotency_key,request_digest,grant_ref,authority_generation,"
                "deadline,can_delegate) VALUES (?,?,?,?,?,?,?,?,?,'grant','generation-1',?,?)",
                (
                    key,
                    turn,
                    session,
                    OWNER,
                    PROJECT,
                    REVISION,
                    parent,
                    key,
                    "c" * 64,
                    9999999999,
                    int(parent is None),
                ),
            )
            db.executemany(
                "INSERT INTO runtime_task_dependencies VALUES (?,?,?)",
                ((key, dependency, parent) for dependency in depends_on),
            )
            db.commit()
            return SimpleNamespace(id=key, turn_id=turn)

        parent = admit("parent", "p")
        child = admit("child", "c", parent.id)
        sibling = admit("sibling", "s", parent.id, (child.id,))
        with db:
            _audit_row(db, "run-legacy")
        yield db, (parent, child, sibling)


def test_migration_preserves_runtime_tasks_and_audit_runs(legacy_db, tmp_path):
    db, _tasks = legacy_db
    tasks = db.execute("SELECT * FROM runtime_tasks ORDER BY rowid").fetchall()
    runs = db.execute("SELECT * FROM audit_runs ORDER BY rowid").fetchall()
    dependencies = db.execute("SELECT * FROM runtime_task_dependencies").fetchall()
    before = canonical_fingerprint(db)

    assert migrate(db) == SCHEMA_VERSION
    after = canonical_fingerprint(db)
    assert {table: after[table] for table in before} == before
    migrated = db.execute("SELECT * FROM runtime_tasks ORDER BY rowid").fetchall()
    assert [row["kind"] for row in migrated] == ["runtime"] * 3
    assert [row["audit_run_id"] for row in migrated] == [None] * 3
    for old, new in zip(tasks, migrated, strict=True):
        columns = old.keys()
        assert [old[key] for key in columns] == [new[key] for key in columns]
    assert [tuple(row) for row in db.execute("SELECT * FROM runtime_task_dependencies")] == [
        tuple(row) for row in dependencies
    ]
    current = db.execute("SELECT * FROM audit_runs ORDER BY rowid").fetchall()
    assert [tuple(row) for row in current] == [tuple(row) for row in runs]
    assert db.execute("PRAGMA foreign_key_check").fetchall() == []
    assert db.execute("PRAGMA integrity_check").fetchone()[0] == "ok"
    with closing(connect(tmp_path / "state.db")) as unsealed:
        unsealed.create_function("kairos_audit_writer", 0, lambda: 0)
        with pytest.raises(sqlite3.IntegrityError, match="seal"), unsealed:
            unsealed.execute("DELETE FROM audit_runs")


def test_migration_is_idempotent_and_survives_reopening(legacy_db, tmp_path):
    db, _ = legacy_db
    assert migrate(db) == SCHEMA_VERSION
    schema = db.execute("SELECT type,name,sql FROM sqlite_master ORDER BY name").fetchall()
    rows = db.execute("SELECT * FROM runtime_tasks ORDER BY rowid").fetchall()
    assert migrate(db) == SCHEMA_VERSION
    with closing(connect(tmp_path / "state.db")) as reopened:
        assert read_schema_version(reopened) == SCHEMA_VERSION
        assert migrate(reopened) == SCHEMA_VERSION
        assert [
            tuple(row)
            for row in reopened.execute("SELECT type,name,sql FROM sqlite_master ORDER BY name")
        ] == [tuple(row) for row in schema]
        assert [
            tuple(row) for row in reopened.execute("SELECT * FROM runtime_tasks ORDER BY rowid")
        ] == [tuple(row) for row in rows]
    # Sem banco `temp` anexado na conexão que migrou (ver as migrações 15 e 17).
    assert [row[1] for row in db.execute("PRAGMA database_list")] == ["main"]


def _audit_task(db, task_id, *, run_id=None, turn=None, kind="audit", project=PROJECT):
    db.execute(
        "INSERT INTO runtime_tasks(id,kind,turn_id,session_id,audit_run_id,principal_id,"
        "project_id,revision,parent_id,idempotency_key,request_digest,grant_ref,"
        "authority_generation,deadline,can_delegate,scope_json,scope_digest,context_json) "
        "VALUES (?,?,?,?,?,?,?,?,NULL,?,?,'ancestor','1',?,0,'{}',?,'{}')",
        (
            task_id,
            kind,
            turn[0] if turn else None,
            turn[1] if turn else None,
            run_id,
            OWNER,
            project,
            REVISION,
            "key-" + task_id,
            "d" * 64,
            time.time() + 60,
            "e" * 64,
        ),
    )


def test_audit_task_requires_exactly_one_canonical_source(legacy_db):
    db, (parent, _child, _sibling) = legacy_db
    migrate(db)
    with db:
        _audit_row(db, "run-new")
    with db:
        _audit_task(db, "audit-ok", run_id="run-new")
    assert db.execute("SELECT kind FROM runtime_tasks WHERE id='audit-ok'").fetchone()[0] == "audit"

    with pytest.raises(sqlite3.IntegrityError, match="UNIQUE"), db:
        _audit_task(db, "audit-twice", run_id="run-new")
    with pytest.raises(sqlite3.IntegrityError, match="CHECK"), db:
        _audit_task(db, "no-source")
    with pytest.raises(sqlite3.IntegrityError, match="CHECK"), db:
        _audit_task(db, "both", run_id="run-legacy", turn=(parent.turn_id, "parent"))
    with pytest.raises(sqlite3.IntegrityError, match="CHECK"), db:
        _audit_task(db, "runtime-run", run_id="run-legacy", kind="runtime")
    with pytest.raises(sqlite3.IntegrityError, match="FOREIGN KEY"), db:
        _audit_task(db, "missing-run", run_id="run-missing")


def test_audit_task_source_must_match_the_task_project(legacy_db):
    db, _ = legacy_db
    migrate(db)
    with db:
        _audit_row(db, "run-other", project="ba0b24d2-58cf-4080-a214-e2ababa437de")
    with pytest.raises(sqlite3.IntegrityError, match="FOREIGN KEY"), db:
        _audit_task(db, "cross", run_id="run-other")
    assert db.execute("SELECT 1 FROM runtime_tasks WHERE id='cross'").fetchone() is None


def test_deadline_block_is_a_sanitized_audit_error_code(legacy_db):
    db, _ = legacy_db
    migrate(db)
    with db:
        _audit_row(db, "run-blocked", state="running")
        db.execute(
            "UPDATE audit_runs SET execution_state='failed',policy_outcome='unknown',"
            "ended_at=started_at,error_code='deadline_exceeded' WHERE id='run-blocked'"
        )
    with pytest.raises(sqlite3.IntegrityError, match="CHECK"), db:
        db.execute("UPDATE audit_runs SET error_code='prazo livre' WHERE id='run-blocked'")
