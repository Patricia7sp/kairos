"""Perfil `runtime_config`: política declarada × estado observado do backend.

A observação é entrada estruturada (ex.: `docker container inspect`) obtida
pelo chamador; este módulo não fala com o daemon. Sem observação, a cobertura
fica `unavailable`; um campo de controle ausente reduz a cobertura. Nada é
inferido a partir de nome, rótulo ou imagem do container.
"""

from __future__ import annotations

import re
import time
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from typing import Any

from kairos_runtime.experimental.worker_policy import (
    SANDBOX_APPARMOR,
    SANDBOX_SECCOMP,
    WorkerPolicy,
)
from kairos_security.checks.detector_contract import AuditContext, DetectorOutput, run_detector
from kairos_security.models import (
    AuditProfile,
    Category,
    CheckError,
    CheckResult,
    CheckState,
    Finding,
    SecurityReport,
    Severity,
)

CONFIGURATION = "runtime_configuration"
ISOLATION = "runtime_isolation"
DETECTOR_VERSION = 1
BACKENDS = ("docker", "local")
_SCOPE = (
    "Compara a WorkerPolicy declarada com a inspeção observada do backend Docker.",
    "O backend local não tem coletor de isolamento: a cobertura fica indisponível.",
    "Achados descrevem o controle divergente sem reproduzir valores observados.",
)
_MISSING = object()


class _Incomplete(Exception):
    """Campo de controle ausente ou de tipo inesperado na observação."""


@dataclass(frozen=True, slots=True)
class RuntimeDeclaration:
    """Backend e política declarados pela configuração `agent_runtime`."""

    backend: str
    policy: WorkerPolicy | None

    def __post_init__(self):
        if self.backend not in BACKENDS:
            raise ValueError("Backend declarado inválido.")
        if (self.backend == "docker") != isinstance(self.policy, WorkerPolicy):
            raise ValueError("Backend docker exige WorkerPolicy; local não aceita política.")


@dataclass(frozen=True, slots=True)
class RuntimeObservation:
    """O que o coletor inspecionou: alvo, backend e inspeção crua.

    `inspected=None` (ou vazio) = não observado. A saída crua de
    `docker container inspect` (lista com um objeto) é aceita e desembrulhada;
    lista com outra cardinalidade é observação inválida.
    """

    target: str
    backend: str | None
    inspected: Any


def _field(source: Any, *path: str) -> Any:
    for key in path:
        if not isinstance(source, Mapping) or key not in source:
            raise _Incomplete
        source = source[key]
    return source


def _list(value: Any) -> list:
    if value is None:
        return []
    if isinstance(value, list):
        return value
    raise _Incomplete


def _finding(control: str, severity: Severity, title: str, remediation: str) -> Finding:
    return Finding(
        id=f"SEC-RT-{control}",
        title=title,
        description=f"Controle de isolamento '{control}' diverge do exigido pela política.",
        severity=severity,
        category=Category.RUNTIME_CONFIG,
        remediation=remediation,
        detector=ISOLATION,
        detector_version=DETECTOR_VERSION,
        confidence="high",
    )


def _user(inspected: Any, _policy: WorkerPolicy) -> Finding | None:
    user = _field(inspected, "Config", "User")
    if type(user) is not str:
        raise _Incomplete
    match = re.fullmatch(r"(\d+)(?::(\d+))?", user)
    if match and int(match.group(1)) != 0:
        return None
    return _finding(
        "user",
        Severity.HIGH,
        "Worker executa como root ou usuário não numérico",
        "Declarar UID:GID numérico sem privilégio (ex.: 10000:10000).",
    )


def _privileged(inspected: Any, _policy: WorkerPolicy) -> Finding | None:
    value = _field(inspected, "HostConfig", "Privileged")
    if type(value) is not bool:
        raise _Incomplete
    if not value:
        return None
    return _finding(
        "privileged",
        Severity.CRITICAL,
        "Worker em modo privilegiado",
        "Remover --privileged.",
    )


def _network(inspected: Any, _policy: WorkerPolicy) -> Finding | None:
    mode = _field(inspected, "HostConfig", "NetworkMode")
    if type(mode) is not str:
        raise _Incomplete
    if mode == "none":
        return None
    return _finding(
        "network",
        Severity.HIGH,
        "Worker com acesso de rede",
        "Usar --network none.",
    )


def _mounts(inspected: Any, _policy: WorkerPolicy) -> Finding | None:
    values = [
        _list(_field(inspected, "Mounts")),
        *(
            _list(_field(inspected, "HostConfig", key))
            for key in ("Binds", "Mounts", "VolumesFrom", "Devices")
        ),
    ]
    if not any(values):
        return None
    return _finding(
        "mounts",
        Severity.CRITICAL,
        "Worker com montagem, volume ou dispositivo do host",
        "Remover binds, volumes e dispositivos; usar somente tmpfs declarados.",
    )


def _capabilities(inspected: Any, _policy: WorkerPolicy) -> Finding | None:
    dropped = _list(_field(inspected, "HostConfig", "CapDrop"))
    added = _list(_field(inspected, "HostConfig", "CapAdd"))
    if any(type(c) is not str for c in (*dropped, *added)):
        raise _Incomplete
    if "ALL" in {c.upper() for c in dropped} and not added:
        return None
    return _finding(
        "capabilities",
        Severity.HIGH,
        "Capabilities do kernel não removidas",
        "Usar --cap-drop ALL sem --cap-add.",
    )


def _security_opts(inspected: Any) -> list[str]:
    opts = _list(_field(inspected, "HostConfig", "SecurityOpt"))
    if any(type(o) is not str for o in opts):
        raise _Incomplete
    return opts


def _no_new_privileges(inspected: Any, _policy: WorkerPolicy) -> Finding | None:
    opts = _security_opts(inspected)
    if "no-new-privileges" in opts or "no-new-privileges:true" in opts:
        return None
    return _finding(
        "no_new_privileges",
        Severity.HIGH,
        "Escalada por setuid não bloqueada",
        "Usar --security-opt no-new-privileges.",
    )


def _seccomp(inspected: Any, policy: WorkerPolicy) -> Finding | None:
    opts = _security_opts(inspected)
    unconfined = any(o in ("seccomp=unconfined", "seccomp:unconfined") for o in opts)
    missing = policy.sandbox and f"seccomp={SANDBOX_SECCOMP}" not in opts
    if not unconfined and not missing:
        return None
    return _finding(
        "seccomp",
        Severity.HIGH,
        "Filtro seccomp ausente ou desabilitado",
        "Aplicar o perfil seccomp declarado pela política.",
    )


def _apparmor(inspected: Any, policy: WorkerPolicy) -> Finding | None:
    profile = _field(inspected, "AppArmorProfile")
    if type(profile) is not str:
        raise _Incomplete
    confined = profile not in ("", "unconfined")
    if confined and (not policy.sandbox or profile == SANDBOX_APPARMOR):
        return None
    return _finding(
        "apparmor",
        Severity.MEDIUM,
        "Perfil AppArmor ausente ou diferente do declarado",
        "Carregar e aplicar o perfil AppArmor exigido pela política.",
    )


def _readonly_rootfs(inspected: Any, _policy: WorkerPolicy) -> Finding | None:
    value = _field(inspected, "HostConfig", "ReadonlyRootfs")
    if type(value) is not bool:
        raise _Incomplete
    if value:
        return None
    return _finding(
        "readonly_rootfs",
        Severity.MEDIUM,
        "Sistema de arquivos raiz gravável",
        "Usar --read-only e tmpfs para os diretórios graváveis.",
    )


def _limits(inspected: Any, _policy: WorkerPolicy) -> Finding | None:
    values = [_field(inspected, "HostConfig", key) for key in ("Memory", "NanoCpus", "PidsLimit")]
    if any(v is not None and type(v) is not int for v in values):
        raise _Incomplete
    if all(v is not None and v > 0 for v in values):
        return None
    return _finding(
        "limits",
        Severity.MEDIUM,
        "Limites de memória, CPU ou processos ausentes",
        "Declarar --memory, --cpus e --pids-limit.",
    )


def _namespaces(inspected: Any, _policy: WorkerPolicy) -> Finding | None:
    modes = [
        _field(inspected, "HostConfig", key)
        for key in ("PidMode", "IpcMode", "UTSMode", "UsernsMode", "CgroupnsMode")
    ]
    if any(type(m) is not str for m in modes):
        raise _Incomplete
    if not any(m == "host" or m.startswith("container:") for m in modes):
        return None
    return _finding(
        "namespaces",
        Severity.HIGH,
        "Namespace compartilhado com o host ou outro container",
        "Manter PID/IPC/UTS/user/cgroup em namespaces privados.",
    )


_CONTROLS: tuple[Callable[[Any, WorkerPolicy], Finding | None], ...] = (
    _user,
    _privileged,
    _network,
    _mounts,
    _capabilities,
    _no_new_privileges,
    _seccomp,
    _apparmor,
    _readonly_rootfs,
    _limits,
    _namespaces,
)


def _divergence(id_: str, title: str, description: str) -> Finding:
    return Finding(
        id=id_,
        title=title,
        description=description,
        severity=Severity.HIGH,
        category=Category.RUNTIME_CONFIG,
        remediation="Recriar o worker pela política declarada e repetir a inspeção.",
        detector=CONFIGURATION,
        detector_version=DETECTOR_VERSION,
        confidence="high",
    )


@dataclass(frozen=True, slots=True)
class RuntimeConfigDetector:
    declaration: RuntimeDeclaration
    check_ids: tuple[str, ...] = (CONFIGURATION, ISOLATION)

    def run(self, snapshot: RuntimeObservation, context: AuditContext) -> DetectorOutput:
        declaration = self.declaration
        observation = snapshot
        if not isinstance(observation, RuntimeObservation):
            return _all(CheckState.FAILED, CheckError.INVALID_RESULT)
        # A observação precisa ser do alvo autorizado, e o alvo, do worker declarado.
        if observation.target != context.target or (
            declaration.policy is not None and context.target != declaration.policy.name
        ):
            return _all(CheckState.FAILED, CheckError.INVALID_RESULT)
        inspected = observation.inspected
        if isinstance(inspected, list) and len(inspected) == 1:
            inspected = inspected[0]
        if inspected is None or (isinstance(inspected, Mapping) and not inspected):
            if declaration.policy is None:
                return _all(CheckState.UNAVAILABLE, CheckError.DETECTOR_UNAVAILABLE)
            return _all(CheckState.UNAVAILABLE, CheckError.TARGET_UNAVAILABLE)
        if observation.backend is None:
            return _all(CheckState.UNAVAILABLE, CheckError.TARGET_UNAVAILABLE)
        if observation.backend != declaration.backend:
            finding = _divergence(
                "SEC-RT-001",
                "Backend observado difere do declarado",
                "O runtime em execução não é o backend declarado na configuração.",
            )
            return DetectorOutput(
                (
                    CheckResult(CONFIGURATION, CheckState.COMPLETED),
                    CheckResult(ISOLATION, CheckState.UNAVAILABLE, CheckError.DETECTOR_UNAVAILABLE),
                ),
                (finding,),
            )
        if declaration.policy is None:
            return _all(CheckState.UNAVAILABLE, CheckError.DETECTOR_UNAVAILABLE)
        if not isinstance(inspected, Mapping):
            return _all(CheckState.FAILED, CheckError.INVALID_RESULT)

        configuration, divergence = _configuration(declaration.policy, inspected)
        isolation, findings = _isolation(declaration.policy, inspected)
        return DetectorOutput((configuration, isolation), (*divergence, *findings))


def _configuration(
    policy: WorkerPolicy, inspected: Mapping
) -> tuple[CheckResult, tuple[Finding, ...]]:
    """Veredito autoritativo: a mesma `WorkerPolicy.validate` que o runtime aplica."""
    if not all(isinstance(inspected.get(k), Mapping) for k in ("Config", "HostConfig")):
        return CheckResult(CONFIGURATION, CheckState.FAILED, CheckError.INVALID_RESULT), ()
    try:
        policy.validate(dict(inspected), require_running=True)
    except (ValueError, TypeError, AttributeError, KeyError):
        finding = _divergence(
            "SEC-RT-002",
            "Configuração do worker diverge da política declarada",
            "A inspeção do worker não corresponde à WorkerPolicy declarada.",
        )
        return CheckResult(CONFIGURATION, CheckState.COMPLETED), (finding,)
    return CheckResult(CONFIGURATION, CheckState.COMPLETED), ()


def _isolation(policy: WorkerPolicy, inspected: Mapping) -> tuple[CheckResult, list[Finding]]:
    """Controles itemizados com severidade; campo ausente reduz a cobertura."""
    findings: list[Finding] = []
    observed = 0
    for control in _CONTROLS:
        try:
            finding = control(inspected, policy)
        except _Incomplete:
            continue
        observed += 1
        if finding is not None:
            findings.append(finding)
    if observed == len(_CONTROLS):
        return CheckResult(ISOLATION, CheckState.COMPLETED), findings
    state = CheckState.PARTIAL if observed else CheckState.FAILED
    return CheckResult(ISOLATION, state, CheckError.INVALID_RESULT), findings


def _all(state: CheckState, error: CheckError) -> DetectorOutput:
    return DetectorOutput(tuple(CheckResult(c, state, error) for c in (CONFIGURATION, ISOLATION)))


def audit_runtime_config(
    declaration: RuntimeDeclaration, observation: RuntimeObservation, context: AuditContext
) -> SecurityReport:
    """Relatório do perfil `runtime_config` para um worker observado."""
    started = time.monotonic()
    output = run_detector(RuntimeConfigDetector(declaration), observation, context)
    report = SecurityReport(
        context.target,
        profile=AuditProfile.RUNTIME_CONFIG,
        checks=output.checks,
        findings=list(output.findings),
        target_revision=context.revision,
        scope_notes=(*_SCOPE, *output.notes),
    )
    report.duration_ms = round((time.monotonic() - started) * 1000, 2)
    return report
