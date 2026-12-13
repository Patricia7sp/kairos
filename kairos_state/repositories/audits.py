"""Admissão idempotente e encerramento atômico de auditorias."""

import json
import sqlite3
import time
from dataclasses import dataclass
from pathlib import Path

from kairos_state.audit_guard import AuditStateGuard


class AuditRequestConflict(RuntimeError):
    """A chave já admite uma solicitação para outra revisão ou escopo."""


class AuditCollectorMismatch(RuntimeError):
    """Uma admissão aberta pertence a outro domínio de trava."""


class HeavyCapacityUnavailable(RuntimeError):
    """A vaga global de trabalho pesado está com outra execução."""


def release_heavy_slot(db, run_id) -> None:
    """Libera a vaga na transação que registra o fim da coleta."""
    db.execute(
        """UPDATE task_heavy_slot SET source_kind=NULL,source_id=NULL,holder=NULL,acquired_at=NULL
        WHERE slot=1 AND source_kind='audit_run' AND source_id=?""",
        (run_id,),
    )


def _acquire_heavy_slot(db, run_id, collector) -> None:
    # Reserva de coleta sem execução aberta é resíduo: a coleta já terminou.
    db.execute(
        """UPDATE task_heavy_slot SET source_kind=NULL,source_id=NULL,holder=NULL,acquired_at=NULL
        WHERE slot=1 AND source_kind='audit_run' AND source_id NOT IN
            (SELECT id FROM audit_runs WHERE execution_state='running')"""
    )
    acquired = db.execute(
        """UPDATE task_heavy_slot SET generation=generation+1,source_kind='audit_run',
            source_id=?,holder=?,acquired_at=?
        WHERE slot=1 AND source_id IS NULL""",
        (run_id, "collector:{}:{}".format(*collector), time.time()),
    ).rowcount
    if acquired != 1:
        raise HeavyCapacityUnavailable()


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
    def __init__(self, db_path: Path, anchor: Path, authority_home: Path):
        self._state = AuditStateGuard(db_path, anchor, authority_home)

    def provision(self):
        with self._state.connection(write=True, provision=True):
            pass

    def _write(self):
        return self._state.connection(write=True)

    @staticmethod
    def _existing(db, *, principal, project, revision, profile, key, scope_digest):
        previous = db.execute(
            """SELECT id,revision,profile,scope_digest FROM audit_runs
            WHERE principal=? AND project=? AND idempotency_key=?""",
            (principal, project, key),
        ).fetchone()
        if previous is None:
            return None
        if (previous["revision"], previous["profile"], previous["scope_digest"]) != (
            revision,
            profile,
            scope_digest,
        ):
            raise AuditRequestConflict()
        return previous["id"]

    def existing(self, **selectors):
        with self._state.connection() as db:
            return self._existing(db, **selectors)

    def admit(self, *, run_id, principal, project, revision, profile, key, scope_digest, collector):
        with self._write() as db:
            previous = self._existing(
                db,
                principal=principal,
                project=project,
                revision=revision,
                profile=profile,
                key=key,
                scope_digest=scope_digest,
            )
            if previous is not None:
                return previous, False
            self.insert_running(
                db,
                run_id=run_id,
                principal=principal,
                project=project,
                revision=revision,
                profile=profile,
                key=key,
                scope_digest=scope_digest,
                collector=collector,
            )
            return run_id, True

    @staticmethod
    def insert_running(
        db, *, run_id, principal, project, revision, profile, key, scope_digest, collector
    ):
        """Admite a coleta na transação do chamador, que detém a trava exclusiva."""
        if (
            db.execute(
                """SELECT 1 FROM audit_runs WHERE execution_state='running'
            AND (collector_device IS NOT ? OR collector_inode IS NOT ?) LIMIT 1""",
                collector,
            ).fetchone()
            is not None
        ):
            raise AuditCollectorMismatch()
        # O chamador detém a trava exclusiva. Nenhum coletor desta
        # identidade pode continuar as linhas sem terminal confirmado.
        db.execute(
            """UPDATE audit_runs SET execution_state='interrupted', error_code='audit_interrupted',
                ended_at=MAX(?,started_at,COALESCE(cancel_requested_at,started_at))
            WHERE execution_state='running' AND collector_device=? AND collector_inode=?""",
            (time.time(), *collector),
        )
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
        _acquire_heavy_slot(db, run_id, collector)

    def finish(self, run_id, *, execution_state, policy_outcome, result=None, error_code=None):
        result_json = json.dumps(result, allow_nan=False) if result is not None else None
        with self._write() as db:
            current = db.execute(
                "SELECT cancel_requested_at FROM audit_runs WHERE id=? AND execution_state='running'",
                (run_id,),
            ).fetchone()
            if current is None:
                raise sqlite3.DatabaseError("encerramento sem admissão ativa")
            if current["cancel_requested_at"] is not None and (
                result_json is not None or error_code == "audit_timeout"
            ):
                execution_state, policy_outcome = "cancelled", "unknown"
                result_json, error_code = None, None
            db.execute(
                """UPDATE audit_runs
                SET ended_at=MAX(?,started_at,COALESCE(cancel_requested_at,started_at)),
                    execution_state=?,policy_outcome=?,result_json=?,error_code=?
                WHERE id=?""",
                (time.time(), execution_state, policy_outcome, result_json, error_code, run_id),
            )
            release_heavy_slot(db, run_id)
            return execution_state

    def request_cancel(self, run_id):
        with self._write() as db:
            db.execute(
                """UPDATE audit_runs SET cancel_requested_at=MAX(?,started_at)
                WHERE id=? AND execution_state='running' AND cancel_requested_at IS NULL
                    AND collector_inode IS NOT NULL""",
                (time.time(), run_id),
            )

    def cancel_requested(self, run_id) -> bool:
        with self._state.connection() as db:
            return (
                db.execute(
                    "SELECT 1 FROM audit_runs WHERE id=? AND cancel_requested_at IS NOT NULL",
                    (run_id,),
                ).fetchone()
                is not None
            )

    def interrupt(self, run_id, collector):
        with self._write() as db:
            release_heavy_slot(db, run_id)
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

    def get_any(self, run_id):
        with self._state.connection() as db:
            return db.execute("SELECT * FROM audit_runs WHERE id=?", (run_id,)).fetchone()

    def get(self, run_id, principal):
        with self._state.connection() as db:
            row = db.execute(
                "SELECT * FROM audit_runs WHERE id=? AND principal=?", (run_id, principal)
            ).fetchone()
        return row
