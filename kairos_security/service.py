"""Serviço interno para auditorias persistidas da exportação autorizada."""

from __future__ import annotations

import hashlib
import json
import logging
import queue
import re
import secrets
import sqlite3
from contextlib import ExitStack, contextmanager
from pathlib import Path

from kairos_filesystem.contract import FilesystemError
from kairos_security import snapshot as scanner
from kairos_security.models import AuditProfile
from kairos_security.policy import AUDIT_POLICY_VERSION, PROFILE_VERSION, assess_audit
from kairos_state.audit_guard import AuditRestoreUnverified
from kairos_state.repositories.audits import AuditRun, AuditRunRepository
from kairos_tools.audit_store import AuditStateUnbound
from kairos_tools.authorization import AuditAuthority, AuthorityDenied, SnapshotAccess, require

_LOG = logging.getLogger(__name__)
_PROFILE = AuditProfile.SNAPSHOT_STATIC
_REQUEST_KEY = r"[a-f0-9]{8}-[a-f0-9]{4}-4[a-f0-9]{3}-[89ab][a-f0-9]{3}-[a-f0-9]{12}"


class AuditRunFailed(RuntimeError):
    """Falha operacional explícita, com código seguro para o chamador."""


def _scope_digest(scope: SnapshotAccess) -> str:
    binding = (scope.export_identity, scope.fingerprint, scope.policy_epoch)
    return hashlib.sha256(json.dumps(binding).encode("ascii")).hexdigest()


@contextmanager
def _storage_errors():
    try:
        yield
    except AuthorityDenied:
        raise
    except (AuditRestoreUnverified, AuditStateUnbound) as exc:
        code = "audit_restore_unverified"
        _LOG.warning(
            "Selo de auditoria sem confirmação",
            extra={"audit_error": code, "audit_reason": str(exc)},
        )
        raise AuditRunFailed(code) from None
    except BlockingIOError:
        code = "audit_storage_busy"
        _LOG.warning("Armazenamento de auditoria ocupado", extra={"audit_error": code})
        raise AuditRunFailed(code) from None
    except (OSError, sqlite3.Error, FilesystemError):
        code = "audit_storage_failed"
        _LOG.warning("Armazenamento de auditoria indisponível", extra={"audit_error": code})
        raise AuditRunFailed(code) from None


class AuditService:
    def __init__(self, authority: AuditAuthority, db_path: Path, *, anchor: Path):
        self._authority = authority
        self._runs = AuditRunRepository(db_path, anchor, authority.home)

    def provision(self):
        """Vincula a base migrada. O operador local executa a ação offline."""
        with _storage_errors(), self._authority.install_audit_state():
            self._runs.provision()

    def submit(
        self, *, principal: str, project: str, revision: str, grant: str, idempotency_key: str
    ) -> str:
        """Registra antes de capturar. Uma admissão existente nunca reinicia a coleta."""
        require(type(idempotency_key) is str and re.fullmatch(_REQUEST_KEY, idempotency_key))
        with _storage_errors(), ExitStack() as collection:
            with self._authority.snapshot_access(principal, project, revision, grant) as scope:
                collector = collection.enter_context(self._authority.collector_lock())
                run_id, created = self._runs.admit(
                    run_id="run_" + secrets.token_hex(32),
                    principal=principal,
                    project=project,
                    revision=revision,
                    profile=_PROFILE,
                    key=idempotency_key,
                    scope_digest=_scope_digest(scope),
                    collector=collector,
                )
            if created:
                self._collect(
                    run_id,
                    principal=principal,
                    project=project,
                    revision=revision,
                    grant=grant,
                    scope=scope,
                )
                with self._authority.snapshot_access(
                    principal, project, revision, grant
                ) as current:
                    require(current == scope)
        return run_id

    def get(self, run_id: str, *, principal: str, grant: str) -> AuditRun:
        """A leitura exige o mesmo principal e permissão vigente de ler a revisão."""
        with _storage_errors(), self._authorized_run(run_id, principal, grant) as admitted:
            row = admitted
            if row["execution_state"] == "running" and row["collector_inode"] is not None:
                with self._authority.collector_lock(recover=True) as observed:
                    expected = (row["collector_device"], row["collector_inode"])
                    if observed == expected and self._runs.interrupt(run_id, observed):
                        _LOG.warning(
                            "Coleta de auditoria interrompida",
                            extra={"audit_error": "audit_interrupted", "run_id": run_id},
                        )
                row = self._runs.get(run_id, principal)
                require(row is not None)
            return AuditRun(
                id=row["id"],
                project=row["project"],
                revision=row["revision"],
                profile=row["profile"],
                started_at=row["started_at"],
                ended_at=row["ended_at"],
                execution_state=row["execution_state"],
                policy_outcome=row["policy_outcome"],
                result=json.loads(row["result_json"]) if row["result_json"] is not None else None,
                error_code=row["error_code"],
                cancel_requested_at=row["cancel_requested_at"],
            )

    def cancel(self, run_id: str, *, principal: str, grant: str) -> None:
        """Grava a intenção. O coletor confirma o cancelamento quando parar."""
        with _storage_errors(), self._authorized_run(run_id, principal, grant) as row:
            if row["execution_state"] == "running":
                if row["collector_inode"] is None:
                    raise AuditRunFailed("audit_collector_unverified")
                self._runs.request_cancel(run_id)

    @contextmanager
    def _authorized_run(self, run_id, principal, grant):
        with self._authority.active_audit_state():
            row = self._runs.get(run_id, principal)
        if row is None:
            raise AuthorityDenied()
        with self._authority.snapshot_access(
            principal, row["project"], row["revision"], grant
        ) as scope:
            require(_scope_digest(scope) == row["scope_digest"])
            yield row

    def _finish_if_cancelled(self, run_id):
        with self._authority.active_audit_state():
            if not self._runs.cancel_requested(run_id):
                return False
            self._runs.finish(run_id, execution_state="cancelled", policy_outcome="unknown")
        return True

    def _collect(self, run_id, *, principal, project, revision, grant, scope):
        if self._finish_if_cancelled(run_id):
            return
        inbox = queue.Queue(maxsize=1)
        try:
            self._authority.capture(principal, project, revision, grant, inbox)
            snapshot = inbox.get_nowait()
            require(
                (snapshot.export_identity, snapshot.fingerprint)
                == (scope.export_identity, scope.fingerprint)
            )
            if self._finish_if_cancelled(run_id):
                return
            report = scanner.audit_snapshot(snapshot)
            if (
                report.profile is not _PROFILE
                or (report.target, report.target_revision) != (project, revision)
                or report.cancelled
            ):
                self._fail(run_id, "invalid_result")
                raise AuditRunFailed("invalid_result")
            assessment = assess_audit(report)
            result = {
                "profile_version": PROFILE_VERSION,
                "policy_version": AUDIT_POLICY_VERSION,
                "threshold": assessment.severity_threshold,
                "coverage_complete": assessment.coverage_complete,
                "checks": [
                    {
                        "id": check.check_id,
                        "state": check.state,
                        "error": check.error,
                        "detector_version": scanner.DETECTOR_VERSIONS.get(check.check_id),
                    }
                    for check in assessment.checks
                ],
                "counts": report.counts_by_severity,
            }
        except AuthorityDenied:
            self._fail(run_id, "authority_denied")
            raise
        except (
            AuditRunFailed,
            AuditRestoreUnverified,
            AuditStateUnbound,
            BlockingIOError,
            sqlite3.Error,
        ):
            raise
        except Exception:  # noqa: BLE001 - Erro do coletor vira falha observável e sanitizada.
            self._fail(run_id, "audit_execution_failed")
            raise AuditRunFailed("audit_execution_failed") from None
        try:
            with self._authority.snapshot_access(principal, project, revision, grant) as current:
                require(current == scope)
                self._runs.finish(
                    run_id,
                    execution_state=assessment.execution_state,
                    policy_outcome=assessment.policy_outcome,
                    result=result,
                )
        except AuthorityDenied:
            self._fail(run_id, "authority_denied")
            raise

    def _fail(self, run_id, code):
        with self._authority.active_audit_state():
            _LOG.warning(
                "Falha em execução de auditoria", extra={"audit_error": code, "run_id": run_id}
            )
            self._runs.finish(
                run_id, execution_state="failed", policy_outcome="unknown", error_code=code
            )
