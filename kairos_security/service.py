"""Serviço interno para auditorias persistidas da exportação autorizada."""

from __future__ import annotations

import hashlib
import json
import logging
import queue
import re
import secrets
import sqlite3
from contextlib import contextmanager
from pathlib import Path

from kairos_security import snapshot as scanner
from kairos_security.models import AuditProfile
from kairos_security.policy import AUDIT_POLICY_VERSION, PROFILE_VERSION, assess_audit
from kairos_state.repositories.audits import AuditRun, AuditRunRepository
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
    except (OSError, sqlite3.Error):
        code = "audit_storage_failed"
        _LOG.warning("Armazenamento de auditoria indisponível", extra={"audit_error": code})
        raise AuditRunFailed(code) from None


class AuditService:
    def __init__(self, authority: AuditAuthority, db_path: Path):
        self._authority = authority
        self._runs = AuditRunRepository(db_path)

    def submit(
        self, *, principal: str, project: str, revision: str, grant: str, idempotency_key: str
    ) -> str:
        """Registra antes de capturar. Uma admissão existente nunca reinicia a coleta."""
        require(type(idempotency_key) is str and re.fullmatch(_REQUEST_KEY, idempotency_key))
        with _storage_errors():
            with self._authority.snapshot_access(principal, project, revision, grant) as scope:
                run_id, created = self._runs.admit(
                    run_id="run_" + secrets.token_hex(32),
                    principal=principal,
                    project=project,
                    revision=revision,
                    profile=_PROFILE,
                    key=idempotency_key,
                    scope_digest=_scope_digest(scope),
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
        with _storage_errors():
            row = self._runs.get(run_id, principal)
            if row is None:
                raise AuthorityDenied()
            with self._authority.snapshot_access(
                principal, row["project"], row["revision"], grant
            ) as scope:
                require(_scope_digest(scope) == row["scope_digest"])
                return AuditRun(
                    id=row["id"],
                    project=row["project"],
                    revision=row["revision"],
                    profile=row["profile"],
                    started_at=row["started_at"],
                    ended_at=row["ended_at"],
                    execution_state=row["execution_state"],
                    policy_outcome=row["policy_outcome"],
                    result=json.loads(row["result_json"])
                    if row["result_json"] is not None
                    else None,
                    error_code=row["error_code"],
                )

    def _collect(self, run_id, *, principal, project, revision, grant, scope):
        inbox = queue.Queue(maxsize=1)
        try:
            self._authority.capture(principal, project, revision, grant, inbox)
            snapshot = inbox.get_nowait()
            require(
                (snapshot.export_identity, snapshot.fingerprint)
                == (scope.export_identity, scope.fingerprint)
            )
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
        except AuditRunFailed:
            raise
        except Exception:  # noqa: BLE001 - Erro do coletor vira falha observável e sanitizada.
            self._fail(run_id, "audit_execution_failed")
            raise AuditRunFailed("audit_execution_failed") from None
        self._runs.finish(
            run_id,
            execution_state=assessment.execution_state,
            policy_outcome=assessment.policy_outcome,
            result=result,
        )

    def _fail(self, run_id, code):
        _LOG.warning(
            "Falha em execução de auditoria", extra={"audit_error": code, "run_id": run_id}
        )
        self._runs.finish(
            run_id, execution_state="failed", policy_outcome="unknown", error_code=code
        )
