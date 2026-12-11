"""Admissão idempotente e encerramento atômico de auditorias."""

import json
import sqlite3
import time
from contextlib import closing, contextmanager
from dataclasses import dataclass
from pathlib import Path

from kairos_state.connection import connect, read_connection, read_schema_version
from kairos_state.schema import SCHEMA_VERSION


class AuditRequestConflict(RuntimeError):
    """A chave já admite uma solicitação para outra revisão ou escopo."""


@dataclass(frozen=True, slots=True)
class AuditRun:
    """Um estado `running` registra admissão sem encerramento confirmado."""

    id: str
    project: str
    revision: str
    profile: str
    started_at: float
    ended_at: float | None
    execution_state: str
    policy_outcome: str
    result: dict | None
    error_code: str | None
    cancel_requested_at: float | None


class AuditRunRepository:
    def __init__(self, db_path: Path):
        self._path = db_path

    @contextmanager
    def _write(self):
        # Valide a versão antes de abrir para escrita, inclusive se o banco sumiu.
        with read_connection(self._path) as db:
            self._check_version(db)
        with closing(connect(self._path)) as db, db:
            db.execute("BEGIN IMMEDIATE")
            self._check_version(db)
            yield db

    @staticmethod
    def _check_version(db):
        if read_schema_version(db) != SCHEMA_VERSION:
            raise sqlite3.DatabaseError("versão de state.db incompatível")

    def admit(self, *, run_id, principal, project, revision, profile, key, scope_digest, collector):
        with self._write() as db:
            previous = db.execute(
                """SELECT id,revision,profile,scope_digest FROM audit_runs
                WHERE principal=? AND project=? AND idempotency_key=?""",
                (principal, project, key),
            ).fetchone()
            if previous is not None:
                if (previous["revision"], previous["profile"], previous["scope_digest"]) != (
                    revision,
                    profile,
                    scope_digest,
                ):
                    raise AuditRequestConflict()
                return previous["id"], False
            db.execute(
                """INSERT INTO audit_runs
                (id,principal,project,revision,profile,idempotency_key,scope_digest,started_at,
                execution_state,policy_outcome,collector_device,collector_inode)
                VALUES (?,?,?,?,?,?,?,?,'running','unknown',?,?)""",
                (
                    run_id,
                    principal,
                    project,
                    revision,
                    profile,
                    key,
                    scope_digest,
                    time.time(),
                    *collector,
                ),
            )
            return run_id, True

    def finish(self, run_id, *, execution_state, policy_outcome, result=None, error_code=None):
        result_json = json.dumps(result, allow_nan=False) if result is not None else None
        with self._write() as db:
            current = db.execute(
                "SELECT cancel_requested_at FROM audit_runs WHERE id=? AND execution_state='running'",
                (run_id,),
            ).fetchone()
            if current is None:
                raise sqlite3.DatabaseError("encerramento sem admissão ativa")
            if current["cancel_requested_at"] is not None and result_json is not None:
                execution_state, policy_outcome, result_json = "cancelled", "unknown", None
            db.execute(
                """UPDATE audit_runs
                SET ended_at=MAX(?,started_at,COALESCE(cancel_requested_at,started_at)),
                    execution_state=?,policy_outcome=?,result_json=?,error_code=?
                WHERE id=?""",
                (time.time(), execution_state, policy_outcome, result_json, error_code, run_id),
            )

    def request_cancel(self, run_id):
        with self._write() as db:
            db.execute(
                """UPDATE audit_runs SET cancel_requested_at=MAX(?,started_at)
                WHERE id=? AND execution_state='running' AND cancel_requested_at IS NULL
                    AND collector_inode IS NOT NULL""",
                (time.time(), run_id),
            )

    def cancel_requested(self, run_id) -> bool:
        with read_connection(self._path) as db:
            self._check_version(db)
            return (
                db.execute(
                    "SELECT 1 FROM audit_runs WHERE id=? AND cancel_requested_at IS NOT NULL",
                    (run_id,),
                ).fetchone()
                is not None
            )

    def interrupt(self, run_id, collector):
        with self._write() as db:
            return (
                db.execute(
                    """UPDATE audit_runs
                SET ended_at=MAX(?,started_at,COALESCE(cancel_requested_at,started_at)),
                    execution_state='interrupted',error_code='audit_interrupted'
                WHERE id=? AND execution_state='running' AND collector_device=? AND collector_inode=?""",
                    (time.time(), run_id, *collector),
                ).rowcount
                == 1
            )

    def get(self, run_id, principal):
        with read_connection(self._path) as db:
            self._check_version(db)
            row = db.execute(
                "SELECT * FROM audit_runs WHERE id=? AND principal=?", (run_id, principal)
            ).fetchone()
        return row
