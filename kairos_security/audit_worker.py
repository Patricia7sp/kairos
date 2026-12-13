"""Processo filho da auditoria estática; executado só via ``audit_process``.

Contrato (estável, verificado pelo pai):

* argv: ``python -m kairos_security.audit_worker <collector_fd>`` — somente o número
  do descritor herdado da trava de coleta; nada sensível em argv.
* stdin: uma requisição JSON limitada (ver ``REQUEST_LIMIT``).
* stdout: exatamente um objeto JSON pequeno, já sanitizado (sem fonte, caminhos ou
  mensagens de erro). Qualquer outra escrita em fd 1 é desviada para /dev/null.
* stderr: descartado pelo pai.
* Cada status tem um código explícito, inclusive cancelamento, custódia
  inconclusiva e contenção.

O descritor da trava é mantido aberto até o término do processo (a trava ``flock``
pertence à descrição de arquivo aberta e só é liberada quando todos os descritores
fecham) e é marcado como não herdável para qualquer ``exec`` futuro.
"""

from __future__ import annotations

import hashlib
import json
import math
import os
import queue
import signal
import stat
import sys
from pathlib import Path

from kairos_security import snapshot as scanner
from kairos_security.policy import (
    AUDIT_POLICY_VERSION,
    PROFILE_VERSION,
    SERVICE_PROFILES,
    assess_audit,
)
from kairos_state.audit_guard import AuditRestoreUnverified
from kairos_state.repositories.audits import AuditRunRepository
from kairos_tools.audit_store import AuditStateUnbound
from kairos_tools.authorization import AuditAuthority, AuthorityDenied, SnapshotAccess, require

REQUEST_LIMIT = 16 << 10
MAX_TIMEOUT = 3600.0
EXIT_OK = 0
EXIT_DENIED = 3
EXIT_INVALID = 4
EXIT_FAILED = 5
EXIT_CANCELLED = 6
EXIT_UNVERIFIED = 7
EXIT_BUSY = 8
#: Desempacotado de ``SERVICE_PROFILES``: anunciar outro perfil sem ligar este
#: consumidor falha na importação, em vez de o anúncio mentir.
(_PROFILE,) = SERVICE_PROFILES
#: Teto de achados identificados no resultado; acima dele a lista é ``None``
#: (tudo ou nada) e o consumidor compara por contagem. Cabe em ``RESULT_LIMIT``.
MAX_FINDING_REFS = 48
FINDING_REF_VERSION = 1
FINDING_RULE = r"[A-Z][A-Z0-9-]{0,31}"
_FIELDS = (
    "home",
    "principal",
    "project",
    "revision",
    "grant",
    "scope",
    "timeout",
    "checkpoint",
    "task",
)
_SCOPE_FIELDS = ("export_identity", "fingerprint", "policy_epoch")


class InvalidAuditResult(RuntimeError):
    """O relatório não corresponde ao alvo/perfil solicitado (código ``invalid_result``)."""


class AuditProcessCancelled(RuntimeError):
    """A coleta observou a intenção persistida antes de iniciar a análise."""


def finding_refs(report, project: str) -> list[dict] | None:
    """Identificação sanitizada por achado: ``ref``, severidade, check e regra.

    ``ref`` é o digest do fingerprint e da ocorrência dele no relatório,
    escopado ao projeto e ao perfil — sem caminho, trecho ou segredo; não
    inclui revisão nem severidade, para que o mesmo achado seja reconhecido em
    outra execução e um agravamento seja visto como agravamento. Cada
    ocorrência tem a própria ``ref`` (o total bate com as contagens). ``None``
    quando algum achado não é identificável ou o total passa do teto.
    """
    import re

    if len(report.findings) > MAX_FINDING_REFS:
        return None
    refs: list[dict] = []
    seen: dict[str, int] = {}
    # O ordinal da ocorrência não pode depender da ordem do relatório: com o
    # mesmo fingerprint em severidades diferentes, a ordem trocada geraria um
    # falso agravamento. Numera depois de ordenar por (fingerprint, severidade).
    rank = {"info": 0, "low": 1, "medium": 2, "high": 3, "critical": 4}
    ordered = sorted(report.findings, key=lambda f: (f.fingerprint, rank[str(f.severity)]))
    for finding in ordered:
        check = finding.detector
        if check not in scanner.DETECTOR_VERSIONS:
            return None
        occurrence = seen.get(finding.fingerprint, 0) + 1
        seen[finding.fingerprint] = occurrence
        canonical = json.dumps(
            [FINDING_REF_VERSION, project, str(_PROFILE), check, finding.fingerprint, occurrence]
        )
        rule = finding.id if isinstance(finding.id, str) else None
        if rule is not None and not re.fullmatch(FINDING_RULE, rule):
            rule = None
        refs.append(
            {
                "ref": hashlib.sha256(canonical.encode("utf-8")).hexdigest()[:32],
                "severity": str(finding.severity),
                "check": check,
                "rule": rule,
            }
        )
    return sorted(refs, key=lambda item: item["ref"])


def collect_snapshot(
    authority, *, principal, project, revision, grant, scope, checkpoint=None, task=None
):
    """Captura via autoridade real, roda os detectores e devolve a projeção sanitizada.

    Retorna ``(execution_state, policy_outcome, result)`` idêntico a ``service._collect``.
    Propaga ``AuthorityDenied``; relatório incoerente levanta ``InvalidAuditResult``.
    """
    inbox = queue.Queue(maxsize=1)
    authority.capture(principal, project, revision, grant, inbox, task=task)
    snapshot = inbox.get_nowait()
    require(
        (snapshot.export_identity, snapshot.fingerprint)
        == (scope.export_identity, scope.fingerprint)
    )
    if checkpoint is not None:
        checkpoint()
    report = scanner.audit_snapshot(snapshot)
    if (
        report.profile is not _PROFILE
        or (report.target, report.target_revision) != (project, revision)
        or report.cancelled
    ):
        raise InvalidAuditResult("invalid_result")
    assessment = assess_audit(report)
    result = {
        "profile_version": PROFILE_VERSION,
        "policy_version": AUDIT_POLICY_VERSION,
        "threshold": str(assessment.severity_threshold),
        "coverage_complete": bool(assessment.coverage_complete),
        "checks": [
            {
                "id": check.check_id,
                "state": str(check.state),
                "error": None if check.error is None else str(check.error),
                "detector_version": scanner.DETECTOR_VERSIONS.get(check.check_id),
            }
            for check in assessment.checks
        ],
        "counts": dict(report.counts_by_severity),
        "findings": finding_refs(report, project),
    }
    return str(assessment.execution_state), str(assessment.policy_outcome), result


def _read_request():
    data = sys.stdin.buffer.read(REQUEST_LIMIT + 1)
    if len(data) > REQUEST_LIMIT:
        raise ValueError("request too large")
    request = json.loads(data.decode("utf-8"))
    if type(request) is not dict or set(request) != set(_FIELDS):
        raise ValueError("bad request")
    scope = request["scope"]
    if type(scope) is not dict or set(scope) != set(_SCOPE_FIELDS):
        raise ValueError("bad scope")
    for key in ("home", "principal", "project", "revision", "grant"):
        if type(request[key]) is not str:
            raise ValueError("bad field")
    if type(scope["export_identity"]) is not str or type(scope["fingerprint"]) is not str:
        raise ValueError("bad scope")
    if type(scope["policy_epoch"]) is not int:
        raise ValueError("bad scope")
    if request["task"] is not None and type(request["task"]) is not str:
        raise ValueError("bad task")
    checkpoint = request["checkpoint"]
    if (
        type(checkpoint) is not list
        or len(checkpoint) != 3
        or not all(type(value) is str for value in checkpoint)
    ):
        raise ValueError("bad checkpoint")
    timeout = request["timeout"]
    if type(timeout) not in (int, float) or not (0 < timeout <= MAX_TIMEOUT):
        raise ValueError("bad timeout")
    return request


def _hold_lock(argv) -> int:
    if len(argv) != 2 or not argv[1].isdigit():
        raise ValueError("bad argv")
    fd = int(argv[1])
    if fd < 3:
        raise ValueError("bad fd")
    if not stat.S_ISREG(os.fstat(fd).st_mode):
        raise ValueError("bad fd")
    # Mantém a trava neste processo, mas nunca a repassa a um exec posterior.
    os.set_inheritable(fd, False)
    return fd


def _arm_deadline(timeout: float) -> None:
    # SIG_DFL para SIGALRM termina o processo: prazo rígido sem threads auxiliares.
    signal.signal(signal.SIGALRM, signal.SIG_DFL)
    signal.pthread_sigmask(signal.SIG_UNBLOCK, {signal.SIGALRM})
    signal.setitimer(signal.ITIMER_REAL, max(0.001, math.ceil(timeout * 1000) / 1000))


def _private_stdout() -> int:
    out = os.dup(1)
    os.set_inheritable(out, False)
    null = os.open(os.devnull, os.O_WRONLY)
    os.dup2(null, 1)
    os.close(null)
    return out


def _emit(out: int, payload: dict) -> None:
    data = json.dumps(payload, separators=(",", ":"), allow_nan=False).encode("ascii")
    view = memoryview(data)
    while view:
        view = view[os.write(out, view) :]


def main(argv) -> int:
    out = _private_stdout()
    try:
        collector = _hold_lock(argv)  # descritor permanece aberto até a saída do processo
        _arm_deadline(5.0)
        request = _read_request()
        _arm_deadline(float(request["timeout"]))
        scope = SnapshotAccess(
            request["scope"]["export_identity"],
            request["scope"]["fingerprint"],
            request["scope"]["policy_epoch"],
        )
        home = Path(request["home"])
        require(home.is_absolute())
        authority = AuditAuthority(home)
        authority.attest_collector(collector)
        state_path, anchor, run_id = request["checkpoint"]
        state_path, anchor = Path(state_path), Path(anchor)
        require(state_path.is_absolute() and anchor.is_absolute())
        runs = AuditRunRepository(state_path, anchor, home)

        def checkpoint():
            with authority.snapshot_access(
                request["principal"],
                request["project"],
                request["revision"],
                request["grant"],
                task=request["task"],
            ) as current:
                require(current == scope)
                if runs.cancel_requested(run_id):
                    raise AuditProcessCancelled()

        state, outcome, result = collect_snapshot(
            authority,
            principal=request["principal"],
            project=request["project"],
            revision=request["revision"],
            grant=request["grant"],
            scope=scope,
            checkpoint=checkpoint,
            task=request["task"],
        )
    except AuthorityDenied:
        _emit(out, {"status": "denied"})
        return EXIT_DENIED
    except InvalidAuditResult:
        _emit(out, {"status": "invalid_result"})
        return EXIT_INVALID
    except AuditProcessCancelled:
        _emit(out, {"status": "cancelled"})
        return EXIT_CANCELLED
    except (AuditRestoreUnverified, AuditStateUnbound):
        _emit(out, {"status": "unverified"})
        return EXIT_UNVERIFIED
    except BlockingIOError:
        _emit(out, {"status": "busy"})
        return EXIT_BUSY
    except Exception:  # noqa: BLE001 - nada bruto sai do filho
        _emit(out, {"status": "failed"})
        return EXIT_FAILED
    _emit(
        out,
        {"status": "ok", "execution_state": state, "policy_outcome": outcome, "result": result},
    )
    return EXIT_OK


if __name__ == "__main__":
    code = main(sys.argv)
    sys.stdout.flush()
    os._exit(code)
