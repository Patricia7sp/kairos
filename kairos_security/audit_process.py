"""Executa a coleta estática em um processo filho local e limitado.

O pai envia uma requisição JSON pelo stdin, aceita apenas um resultado estruturado
e pequeno pelo stdout (validado campo a campo) e descarta o stderr. O descritor da
trava de coleta é repassado por ``pass_fds``; enquanto o filho existir, ele mantém
a trava (lease). O pai só declara o filho parado depois de confirmar a saída.

Classificação de resultados:

* ``AuthorityDenied`` (classe existente) — filho reportou negação de autoridade.
* ``AuditProcessFailed("invalid_result")`` — relatório incoerente com alvo/perfil,
  ou resposta do filho fora do contrato (JSON inválido, campos/valores inesperados,
  código de saída divergente, saída grande demais).
* ``AuditProcessFailed("audit_execution_failed")`` — falha interna sanitizada no filho
  ou término por sinal que não seja o prazo.
* ``AuditProcessTimedOut`` — prazo excedido (pai ou SIGALRM do filho); saída confirmada.
* ``AuditProcessUnconfirmed`` — não foi possível provar a saída do filho dentro da
  carência; o filho continua segurando o descritor da trava herdado.
"""

from __future__ import annotations

import json
import math
import os
import re
import signal
import subprocess
import sys
import time
from contextlib import suppress
from pathlib import Path
from threading import Thread

from kairos_security import audit_worker as worker
from kairos_security import snapshot as scanner
from kairos_security.models import CheckError, CheckState, Severity
from kairos_security.policy import (
    AUDIT_POLICY_VERSION,
    PROFILE_VERSION,
    ExecutionState,
    PolicyOutcome,
)
from kairos_state.audit_guard import AuditRestoreUnverified
from kairos_tools.authorization import AuditAuthority, AuthorityDenied, SnapshotAccess

KILL_GRACE_SECONDS = 5.0
RESULT_LIMIT = 8 << 10
MAX_TIMEOUT = worker.MAX_TIMEOUT
_ROOT = Path(__file__).resolve().parents[1]
_CHECK_IDS = ("snapshot_inventory", "snapshot_secrets", "snapshot_sast")
_RESULT_KEYS = {
    "profile_version",
    "policy_version",
    "threshold",
    "coverage_complete",
    "checks",
    "counts",
    "findings",
}


#: Ambiente do coletor: só o que o interpretador e a medição de cobertura usam.
#: Credenciais e tokens do processo pai nunca chegam ao filho.
_WORKER_ENV = frozenset(
    {
        "PATH",
        "LANG",
        "LC_ALL",
        "LC_CTYPE",
        "TZ",
        "TMPDIR",
        "KAIROS_HOME",
        "COVERAGE_PROCESS_START",
        "COVERAGE_FILE",
        "KAIROS_COVERAGE_ROOT",
    }
)


def worker_environment(environ) -> dict[str, str]:
    """Allowlist explícita; um nome novo de variável não passa por omissão."""
    return {key: value for key, value in environ.items() if key in _WORKER_ENV}


def validate_report(execution_state, policy_outcome, result) -> tuple[str, str, dict]:
    """Confere um relatório **persistido** contra o contrato da saída do filho.

    Tolera só a ausência de ``findings``: um resultado gravado antes dos
    achados identificados (E1.7) continua entregável, mas perfil, política e
    detectores precisam estar nas versões vigentes. Com ``findings``, a lista
    é validada contra as contagens como na saída nova.
    """
    return _validated_report(
        {
            "status": "ok",
            "execution_state": execution_state,
            "policy_outcome": policy_outcome,
            "result": result,
        },
        findings_optional=True,
    )


class AuditProcessTimedOut(RuntimeError):
    """Prazo excedido; a saída do filho foi confirmada."""


class AuditProcessUnconfirmed(RuntimeError):
    """Término não confirmado; o filho ainda pode segurar a trava herdada."""


class AuditProcessFailed(RuntimeError):
    """Falha sanitizada; ``args[0]`` é o código seguro."""


def _invalid():
    return AuditProcessFailed("invalid_result")


def _stop(proc: subprocess.Popen) -> bool:
    """Mata e aguarda por uma carência finita. True somente com saída confirmada."""
    try:
        proc.kill()
    except OSError:
        pass
    try:
        proc.wait(timeout=KILL_GRACE_SECONDS)
    except subprocess.TimeoutExpired:
        return False
    except BaseException:  # noqa: BLE001 - interrupção durante a espera: sem prova de saída
        return proc.poll() is not None
    return True


def _is_count(value) -> bool:
    return type(value) is int and 0 <= value < 2**31


#: Estados de check que contam como cobertos.
_COVERED = frozenset({CheckState.COMPLETED.value, CheckState.NOT_APPLICABLE.value})


def validate_audit_result(result, *, legacy: bool = False, findings_optional: bool = False) -> dict:
    """Contrato do resultado sanitizado; ``AuditProcessFailed("invalid_result")``.

    ``legacy=True`` é para **ler** resultados persistidos: aceita a ausência
    de ``findings`` (o consumidor compara por contagem) e versões anteriores
    de perfil, política e detector (o consumidor compara a base).
    ``findings_optional=True`` aceita só a ausência de ``findings`` e mantém as
    versões vigentes. Resultado novo do coletor é validado estrito: campo
    presente e versões vigentes.
    """
    _validate_result_keys(result, missing_allowed=legacy or findings_optional)
    _validate_header(result, legacy=legacy)
    _validate_checks(result["checks"], legacy=legacy)
    # A cobertura declarada precisa bater com o estado dos checks, como no
    # produtor (`assess_audit`) e no monitor do cron.
    complete = bool(result["checks"]) and all(
        check["state"] in _COVERED for check in result["checks"]
    )
    if result["coverage_complete"] != complete:
        raise _invalid()
    counts = result["counts"]
    _validate_counts(counts)
    if "findings" in result:
        _validate_findings(result["findings"], counts)
    return result


def _validate_result_keys(result, *, missing_allowed: bool) -> None:
    """Conjunto exato de chaves; sem ``findings`` só quando o modo permite."""
    keys = set(result) if type(result) is dict else None
    if keys == _RESULT_KEYS:
        return
    if not (missing_allowed and keys == _RESULT_KEYS - {"findings"}):
        raise _invalid()


def _version_ok(value, current, *, legacy: bool) -> bool:
    """Versão vigente; com ``legacy``, também uma versão inteira anterior."""
    if value == current and type(value) is type(current):
        return True
    return legacy and type(current) is int and type(value) is int and 0 < value <= current


def _validate_header(result, *, legacy: bool) -> None:
    """Versões de perfil e política, limiar e cobertura."""
    if (
        not _version_ok(result["profile_version"], PROFILE_VERSION, legacy=legacy)
        or not _version_ok(result["policy_version"], AUDIT_POLICY_VERSION, legacy=legacy)
        or type(result["threshold"]) is not str
        or result["threshold"] not in {s.value for s in Severity}
        or type(result["coverage_complete"]) is not bool
    ):
        raise _invalid()


def _validate_checks(checks, *, legacy: bool) -> None:
    """Um registro por check esperado, sem repetição."""
    if type(checks) is not list or len(checks) != len(_CHECK_IDS):
        raise _invalid()
    seen: set[str] = set()
    for check in checks:
        _validate_check(check, seen, legacy=legacy)


def _validate_check(check, seen: set[str], *, legacy: bool) -> None:
    if type(check) is not dict or set(check) != {"id", "state", "error", "detector_version"}:
        raise _invalid()
    cid = check["id"]
    if type(cid) is not str or cid not in _CHECK_IDS or cid in seen:
        raise _invalid()
    seen.add(cid)
    if type(check["state"]) is not str or check["state"] not in {s.value for s in CheckState}:
        raise _invalid()
    error = check["error"]
    if error is not None and (type(error) is not str or error not in {e.value for e in CheckError}):
        raise _invalid()
    if not _version_ok(
        check["detector_version"], scanner.DETECTOR_VERSIONS.get(cid), legacy=legacy
    ):
        raise _invalid()


def _validate_counts(counts) -> None:
    if (
        type(counts) is not dict
        or set(counts) != {s.value for s in Severity}
        or not all(_is_count(v) for v in counts.values())
    ):
        raise _invalid()


def _validate_findings(findings, counts) -> None:
    """``None`` (não identificáveis/acima do teto) ou a lista ordenada e única."""
    if findings is None:
        return
    if type(findings) is not list or len(findings) > worker.MAX_FINDING_REFS:
        raise _invalid()
    refs = []
    per_severity = dict.fromkeys(counts, 0)
    for item in findings:
        if type(item) is not dict or set(item) != {"ref", "severity", "check", "rule"}:
            raise _invalid()
        if type(item["ref"]) is not str or not re.fullmatch(r"[a-f0-9]{32}", item["ref"]):
            raise _invalid()
        if type(item["severity"]) is not str or item["severity"] not in per_severity:
            raise _invalid()
        if type(item["check"]) is not str or item["check"] not in scanner.DETECTOR_VERSIONS:
            raise _invalid()
        rule = item["rule"]
        if rule is not None and (
            type(rule) is not str or not re.fullmatch(worker.FINDING_RULE, rule)
        ):
            raise _invalid()
        refs.append(item["ref"])
        per_severity[item["severity"]] += 1
    # Uma ``ref`` por ocorrência: a lista identifica exatamente o que foi contado.
    if refs != sorted(set(refs)) or per_severity != counts:
        raise _invalid()


def _interpret(returncode: int, stdout: bytes) -> tuple[str, str, dict]:
    if returncode == -signal.SIGALRM:
        raise AuditProcessTimedOut("audit_timeout")
    if returncode < 0:
        raise AuditProcessFailed("audit_execution_failed")
    if len(stdout) > RESULT_LIMIT:
        raise _invalid()
    try:
        payload = json.loads(stdout.decode("ascii"))
    except (UnicodeDecodeError, ValueError):
        raise _invalid() from None
    if type(payload) is not dict:
        raise _invalid()
    status = payload.get("status")
    expected = {
        "ok": worker.EXIT_OK,
        "denied": worker.EXIT_DENIED,
        "invalid_result": worker.EXIT_INVALID,
        "failed": worker.EXIT_FAILED,
        "cancelled": worker.EXIT_CANCELLED,
        "unverified": worker.EXIT_UNVERIFIED,
        "busy": worker.EXIT_BUSY,
    }
    if type(status) is not str or status not in expected or returncode != expected[status]:
        raise _invalid()
    if status != "ok":
        if set(payload) != {"status"}:
            raise _invalid()
        errors = {
            "denied": AuthorityDenied,
            "invalid_result": _invalid,
            "failed": lambda: AuditProcessFailed("audit_execution_failed"),
            "cancelled": worker.AuditProcessCancelled,
            "unverified": lambda: AuditRestoreUnverified("collector_checkpoint_unverified"),
            "busy": BlockingIOError,
        }
        raise errors[status]()
    return _validated_report(payload)


def _validated_report(payload, *, findings_optional=False):
    if set(payload) != {"status", "execution_state", "policy_outcome", "result"}:
        raise _invalid()
    state, outcome = payload["execution_state"], payload["policy_outcome"]
    if (
        type(state) is not str
        or state not in {s.value for s in ExecutionState}
        or state == ExecutionState.CANCELLED
    ):
        raise _invalid()
    if type(outcome) is not str or outcome not in {o.value for o in PolicyOutcome}:
        raise _invalid()
    result = validate_audit_result(payload["result"], findings_optional=findings_optional)
    if outcome == PolicyOutcome.PASS and (
        state != ExecutionState.COMPLETED or not result["coverage_complete"]
    ):
        raise _invalid()
    if (state == ExecutionState.COMPLETED) != result["coverage_complete"]:
        raise _invalid()
    return state, outcome, result


def run_snapshot(
    authority: AuditAuthority,
    *,
    principal,
    project,
    revision,
    grant,
    scope: SnapshotAccess,
    collector_fd: int,
    timeout: float,
    checkpoint: tuple[Path, Path, str],
    task: str | None = None,
) -> tuple[str, str, dict]:
    """Coleta em processo filho. Retorna ``(execution_state, policy_outcome, result)``."""
    if type(collector_fd) is not int or collector_fd < 3:
        raise AuditProcessFailed("audit_execution_failed")
    if (
        type(timeout) not in (int, float)
        or not math.isfinite(timeout)
        or not (0 < timeout <= MAX_TIMEOUT)
    ):
        raise AuditProcessFailed("audit_execution_failed")
    try:
        request = json.dumps(
            {
                "home": str(authority.home),
                "principal": principal,
                "project": project,
                "revision": revision,
                "grant": grant,
                "scope": {
                    "export_identity": scope.export_identity,
                    "fingerprint": scope.fingerprint,
                    "policy_epoch": scope.policy_epoch,
                },
                "timeout": float(timeout),
                "checkpoint": [str(value) for value in checkpoint],
                "task": task,
            },
            allow_nan=False,
        ).encode("utf-8")
    except (TypeError, ValueError):
        raise AuditProcessFailed("audit_execution_failed") from None
    if len(request) > worker.REQUEST_LIMIT:
        raise AuditProcessFailed("audit_execution_failed")

    deadline = time.monotonic() + timeout
    try:
        proc = subprocess.Popen(  # noqa: S603 - interpretador e módulo fixos, argumento é só o FD
            [sys.executable, "-m", "kairos_security.audit_worker", str(collector_fd)],
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL,
            pass_fds=(collector_fd,),
            close_fds=True,
            cwd=_ROOT,
            env=worker_environment(os.environ),
        )
    except OSError:
        raise AuditProcessFailed("audit_execution_failed") from None

    stdout = _exchange(proc, request, deadline)
    return _interpret(proc.returncode, stdout)


def _exchange(proc, request, deadline):
    try:
        stdout, _ = proc.communicate(request, timeout=max(0, deadline - time.monotonic()))
    except subprocess.TimeoutExpired:
        if not _stop(proc):
            Thread(target=proc.wait, daemon=True).start()
            raise AuditProcessUnconfirmed("audit_termination_unconfirmed") from None
        raise AuditProcessTimedOut("audit_timeout") from None
    except BaseException:
        if not _stop(proc):
            Thread(target=proc.wait, daemon=True).start()
            raise AuditProcessUnconfirmed("audit_termination_unconfirmed") from None
        raise
    finally:
        for pipe in (proc.stdin, proc.stdout):
            if pipe is not None:
                with suppress(OSError):
                    pipe.close()
    if time.monotonic() >= deadline:
        raise AuditProcessTimedOut("audit_timeout")
    return stdout
