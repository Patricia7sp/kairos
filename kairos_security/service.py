"""Serviço interno para auditorias persistidas da exportação autorizada."""

from __future__ import annotations

import json
import logging
import math
import re
import secrets
import sqlite3
from contextlib import ExitStack, contextmanager
from pathlib import Path

from kairos_filesystem.contract import FilesystemError
from kairos_security.audit_process import (
    MAX_TIMEOUT,
    AuditProcessFailed,
    AuditProcessTimedOut,
    AuditProcessUnconfirmed,
    run_snapshot,
    validate_audit_result,
)
from kairos_security.audit_worker import AuditProcessCancelled, InvalidAuditResult
from kairos_security.policy import SERVICE_PROFILES
from kairos_state.audit_guard import AuditRestoreUnverified
from kairos_state.repositories.audits import (
    AuditCollectorMismatch,
    AuditRun,
    AuditRunRepository,
    HeavyCapacityUnavailable,
)
from kairos_tools.audit_store import AuditStateUnbound
from kairos_tools.authorization import AuditAuthority, AuthorityDenied, require
from kairos_tools.authorization import scope_digest as _scope_digest

_LOG = logging.getLogger(__name__)
#: Desempacotado de ``SERVICE_PROFILES``: anunciar outro perfil sem ligar este
#: consumidor falha na importação, em vez de o anúncio mentir.
(_PROFILE,) = SERVICE_PROFILES
_REQUEST_KEY = r"[a-f0-9]{8}-[a-f0-9]{4}-4[a-f0-9]{3}-[89ab][a-f0-9]{3}-[a-f0-9]{12}"


class AuditRunFailed(RuntimeError):
    """Falha operacional explícita, com código seguro para o chamador."""


@contextmanager
def _storage_errors():
    try:
        yield
    except AuthorityDenied:
        raise
    except AuditCollectorMismatch:
        raise AuditRunFailed("audit_collector_unverified") from None
    except HeavyCapacityUnavailable:
        raise AuditRunFailed("audit_capacity_unavailable") from None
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


#: Projeção pública de um ``result_json`` gravado que não decodifica como objeto.
RESULT_CORRUPT = "audit_result_corrupt"


def stored_outcome(
    execution_state: str,
    policy_outcome: str,
    error_code: str | None,
    result_json,
    *,
    run_id: str | None = None,
    contract: bool = True,
) -> tuple[str, str, dict | None, str | None]:
    """``(estado, política, resultado, erro)`` de um registro gravado de coleta.

    Fail closed: ``result_json`` que não decodifica como objeto vira
    ``failed``/``unknown`` sem resultado e com ``audit_result_corrupt``. Com
    ``contract`` (leitura pelo serviço), o objeto também precisa cumprir o
    contrato de resultados persistidos no modo legado, que aceita execuções
    antigas. Sem ``contract``, quem chama valida o contrato e dá a própria
    causa (a conclusão da E4.4 usa ``output_invalid``). Nada do conteúdo nem
    do caminho vai para o log; o registro gravado não é alterado.
    """
    if result_json is None:
        return execution_state, policy_outcome, None, error_code
    try:
        result = json.loads(result_json)
        if type(result) is not dict:
            raise TypeError("resultado gravado não é objeto")
        if contract:
            validate_audit_result(result, legacy=True)
    except (AuditProcessFailed, ValueError, TypeError, KeyError, RecursionError):
        _LOG.warning(
            "Resultado de auditoria gravado ilegível",
            extra={"audit_error": RESULT_CORRUPT, "run_id": run_id},
        )
        return "failed", "unknown", None, RESULT_CORRUPT
    return execution_state, policy_outcome, result, error_code


class AuditService:
    def __init__(
        self, authority: AuditAuthority, db_path: Path, *, anchor: Path, timeout: float = 60.0
    ):
        if (
            type(timeout) not in (int, float)
            or not math.isfinite(timeout)
            or not 0 < timeout <= MAX_TIMEOUT
        ):
            raise ValueError("Prazo de auditoria inválido.")
        self._authority = authority
        self._db_path = db_path.absolute()
        self._anchor = anchor.absolute()
        self._timeout = timeout
        self._runs = AuditRunRepository(self._db_path, self._anchor, authority.home)
        self._run_snapshot = run_snapshot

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
                selectors = dict(
                    principal=principal,
                    project=project,
                    revision=revision,
                    profile=_PROFILE,
                    key=idempotency_key,
                    scope_digest=_scope_digest(scope),
                )
                existing = self._runs.existing(**selectors)
                if existing is not None:
                    return existing
                collector = collection.enter_context(
                    self._authority.collector_lock(recover=True, descriptor=True)
                )
                if collector is None:
                    raise AuditRunFailed("audit_capacity_unavailable")
                run_id, created = self._runs.admit(
                    run_id="run_" + secrets.token_hex(32),
                    collector=collector.identity,
                    **selectors,
                )
            if created:
                self._collect(
                    run_id,
                    principal=principal,
                    project=project,
                    revision=revision,
                    grant=grant,
                    scope=scope,
                    collector_fd=collector.descriptor,
                )
                with self._authority.snapshot_access(
                    principal, project, revision, grant
                ) as current:
                    require(current == scope)
        return run_id

    def collect_admitted(
        self, run_id, *, principal, project, revision, grant, scope, collector_fd, timeout, task
    ) -> None:
        """Coleta de uma admissão já confirmada por outro serviço canônico (tarefa delegada).

        O grant delegado só vale para a coleta cuja chave é ``task:<tarefa>``.
        O registro terminal fecha o grant antes do commit; o de um resultado
        revalida grant e escopo na mesma transação da autoridade.
        """
        with _storage_errors():
            with self._authority.active_audit_state():
                row = self._runs.get(run_id, principal)
            require(
                row is not None
                and type(task) is str
                and row["idempotency_key"] == f"task:{task}"
                and (row["project"], row["revision"]) == (project, revision)
            )
            self._collect(
                run_id,
                principal=principal,
                project=project,
                revision=revision,
                grant=grant,
                scope=scope,
                collector_fd=collector_fd,
                timeout=timeout,
                task=task,
                owner=(principal, project, revision),
            )

    def block_admitted(self, run_id: str, code: str, *, task=None, owner=None) -> None:
        """Encerra antes de liberar o snapshot: autorização ou prazo, com código sanitizado."""
        require(code in ("authority_denied", "deadline_exceeded"))
        with _storage_errors():
            self._fail(run_id, code, task=task, owner=owner)

    def request_cancel_admitted(self, run_id: str) -> None:
        """Intenção de cancelamento pedida por um controle confiável (kill switch).

        Sem grant de operador: só o backend aciona, e o efeito é parar a coleta.
        """
        with _storage_errors(), self._authority.active_audit_state():
            row = self._runs.get_any(run_id)
            if row is not None and row["execution_state"] == "running":
                if row["collector_inode"] is None:
                    raise AuditRunFailed("audit_collector_unverified")
                self._runs.request_cancel(run_id)

    def get(self, run_id: str, *, principal: str, grant: str) -> AuditRun:
        """A leitura exige o mesmo principal e permissão vigente de ler a revisão."""
        with _storage_errors():
            with self._authorized_run(run_id, principal, grant) as admitted:
                row = admitted
            # A reconciliação roda fora da conexão da autoridade: fechar o grant
            # de uma tarefa abre a autoridade para escrita.
            if row["execution_state"] == "running" and row["collector_inode"] is not None:
                with self._authority.collector_lock(recover=True) as observed:
                    expected = (row["collector_device"], row["collector_inode"])
                    if observed == expected and self._interrupt(run_id, observed, row):
                        _LOG.warning(
                            "Coleta de auditoria interrompida",
                            extra={"audit_error": "audit_interrupted", "run_id": run_id},
                        )
                with self._authority.active_audit_state():
                    row = self._runs.get(run_id, principal)
                require(row is not None)
            execution_state, policy_outcome, result, error_code = stored_outcome(
                row["execution_state"],
                row["policy_outcome"],
                row["error_code"],
                row["result_json"],
                run_id=row["id"],
            )
            return AuditRun(
                id=row["id"],
                project=row["project"],
                revision=row["revision"],
                profile=row["profile"],
                started_at=row["started_at"],
                ended_at=row["ended_at"],
                execution_state=execution_state,
                policy_outcome=policy_outcome,
                result=result,
                error_code=error_code,
                cancel_requested_at=row["cancel_requested_at"],
            )

    def _interrupt(self, run_id, observed, row) -> bool:
        """Interrompe com a trava do coletor; o grant de tarefa fecha antes do registro."""
        task = _task_of(row)
        if task is not None:
            self._authority.close_delegated(
                task_id=task,
                principal=row["principal"],
                project=row["project"],
                revision=row["revision"],
            )
        return self._runs.interrupt(run_id, observed)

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

    def _finish_if_cancelled(self, run_id, *, task=None, owner=None):
        with self._authority.active_audit_state():
            if not self._runs.cancel_requested(run_id):
                return False
        self._close(task, owner)
        with self._authority.active_audit_state():
            self._runs.finish(run_id, execution_state="cancelled", policy_outcome="unknown")
        return True

    def _close(self, task, owner, scope=None):
        if task is not None:
            principal, project, revision = owner
            self._authority.close_delegated(
                task_id=task, principal=principal, project=project, revision=revision, scope=scope
            )

    def _collect(
        self,
        run_id,
        *,
        principal,
        project,
        revision,
        grant,
        scope,
        collector_fd,
        timeout=None,
        task=None,
        owner=None,
    ):
        marks = {"task": task, "owner": owner}
        if self._finish_if_cancelled(run_id, **marks):
            return
        try:
            execution, outcome, result = self._run_snapshot(
                self._authority,
                principal=principal,
                project=project,
                revision=revision,
                grant=grant,
                scope=scope,
                collector_fd=collector_fd,
                timeout=self._timeout if timeout is None else timeout,
                checkpoint=(self._db_path, self._anchor, run_id),
                task=task,
            )
        except AuthorityDenied:
            self._fail(run_id, "authority_denied", **marks)
            raise
        except AuditProcessCancelled:
            if self._finish_if_cancelled(run_id, **marks):
                return
            self._fail(run_id, "invalid_result", **marks)
            raise AuditRunFailed("invalid_result") from None
        except AuditProcessUnconfirmed:
            _LOG.warning(
                "Parada do coletor sem confirmação",
                extra={"audit_error": "audit_termination_unconfirmed", "run_id": run_id},
            )
            raise AuditRunFailed("audit_termination_unconfirmed") from None
        except AuditProcessTimedOut:
            terminal = self._finish_result(
                run_id,
                principal=principal,
                project=project,
                revision=revision,
                grant=grant,
                scope=scope,
                execution="failed",
                outcome="unknown",
                error_code="audit_timeout",
                **marks,
            )
            if terminal == "cancelled":
                return
            _LOG.warning(
                "Prazo de auditoria esgotado",
                extra={"audit_error": "audit_timeout", "run_id": run_id},
            )
            raise AuditRunFailed("audit_timeout") from None
        except (AuditProcessFailed, InvalidAuditResult) as exc:
            code = "invalid_result" if str(exc) == "invalid_result" else "audit_execution_failed"
            self._fail(run_id, code, **marks)
            raise AuditRunFailed(code) from None
        except (
            AuditRunFailed,
            AuditRestoreUnverified,
            AuditStateUnbound,
            BlockingIOError,
            sqlite3.Error,
        ):
            raise
        except Exception:  # noqa: BLE001 - falha da coleta fica explícita e sanitizada
            self._fail(run_id, "audit_execution_failed", **marks)
            raise AuditRunFailed("audit_execution_failed") from None
        self._finish_result(
            run_id,
            principal=principal,
            project=project,
            revision=revision,
            grant=grant,
            scope=scope,
            execution=execution,
            outcome=outcome,
            result=result,
            **marks,
        )

    def _finish_result(
        self,
        run_id,
        *,
        principal,
        project,
        revision,
        grant,
        scope,
        execution,
        outcome,
        result=None,
        error_code=None,
        task=None,
        owner=None,
    ):
        try:
            if task is not None:
                # Revalida e fecha o grant da tarefa numa transação da autoridade,
                # antes do commit terminal da coleta.
                self._close(task, owner, scope)
                with self._authority.active_audit_state():
                    return self._runs.finish(
                        run_id,
                        execution_state=execution,
                        policy_outcome=outcome,
                        result=result,
                        error_code=error_code,
                    )
            with self._authority.snapshot_access(principal, project, revision, grant) as current:
                require(current == scope)
                return self._runs.finish(
                    run_id,
                    execution_state=execution,
                    policy_outcome=outcome,
                    result=result,
                    error_code=error_code,
                )
        except AuthorityDenied:
            self._fail(run_id, "authority_denied", task=task, owner=owner)
            raise

    def _fail(self, run_id, code, *, task=None, owner=None):
        self._close(task, owner)
        with self._authority.active_audit_state():
            _LOG.warning(
                "Falha em execução de auditoria", extra={"audit_error": code, "run_id": run_id}
            )
            self._runs.finish(
                run_id, execution_state="failed", policy_outcome="unknown", error_code=code
            )


def _task_of(row):
    key = row["idempotency_key"]
    return key[len("task:") :] if key.startswith("task:") else None
