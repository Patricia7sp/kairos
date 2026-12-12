"""Contrato comum dos detectores de E1.3.

O plano propõe `Detector.run(snapshot, context) -> CheckResult`. Um detector
pode cobrir mais de um check obrigatório e produzir achados; por isso `run`
devolve `DetectorOutput` (checks + achados) e `run_detector` normaliza a saída
contra os checks declarados. O contexto carrega só alvo, revisão e egress
aprovado — nunca credenciais.
"""

from __future__ import annotations

import ipaddress
from collections.abc import Sequence
from dataclasses import dataclass
from typing import Any, Protocol
from urllib.parse import urlsplit

from kairos_security.models import CheckError, CheckResult, CheckState, Finding

_LOOPBACK_NAMES = frozenset({"localhost"})


def normalize_origin(origin: str) -> str:
    """Origem `esquema://host[:porta]`; recusa userinfo, caminho, query e fragmento."""
    if type(origin) is not str or not origin or origin != origin.strip():
        raise ValueError("Origem de egress inválida.")
    parts = urlsplit(origin)
    try:
        port = parts.port
    except ValueError:
        raise ValueError("Origem de egress inválida.") from None
    host = parts.hostname
    if (
        not host
        or parts.username is not None
        or parts.password is not None
        or parts.path not in ("", "/")
        or parts.query
        or parts.fragment
    ):
        raise ValueError("Origem de egress inválida.")
    if parts.scheme == "http":
        try:
            loopback = ipaddress.ip_address(host).is_loopback
        except ValueError:
            loopback = host in _LOOPBACK_NAMES
        if not loopback:
            raise ValueError("Egress em texto claro só é aceito em loopback.")
    elif parts.scheme != "https":
        raise ValueError("Origem de egress inválida.")
    netloc = f"[{host}]" if ":" in host else host
    return f"{parts.scheme}://{netloc}" + (f":{port}" if port is not None else "")


@dataclass(frozen=True, slots=True)
class AuditContext:
    """Alvo autorizado e egress aprovado. Não há campo para credencial."""

    target: str
    revision: str | None
    approved_egress: frozenset[str] = frozenset()

    def __post_init__(self):
        if type(self.target) is not str or not self.target.strip():
            raise ValueError("Alvo de auditoria inválido.")
        if self.revision is not None and (type(self.revision) is not str or not self.revision):
            raise ValueError("Revisão inválida.")
        if not isinstance(self.approved_egress, frozenset):
            raise ValueError("Egress aprovado deve ser frozenset.")
        normalized = frozenset(normalize_origin(origin) for origin in self.approved_egress)
        object.__setattr__(self, "approved_egress", normalized)

    def allows(self, origin: str | None) -> bool:
        if origin is None:
            return True
        try:
            return normalize_origin(origin) in self.approved_egress
        except ValueError:
            return False


@dataclass(frozen=True, slots=True)
class DetectorOutput:
    checks: tuple[CheckResult, ...]
    findings: tuple[Finding, ...] = ()


class Detector(Protocol):
    check_ids: tuple[str, ...]

    def run(self, snapshot: Any, context: AuditContext) -> DetectorOutput: ...


def run_detector(detector: Detector, snapshot: Any, context: AuditContext) -> DetectorOutput:
    """Executa o detector e devolve exatamente um resultado por check declarado.

    Exceção vira `failed/collection_error` sem mensagem (pode conter dados do
    alvo); check omitido, duplicado ou inventado vira `failed/invalid_result`.
    Achados válidos já produzidos são preservados.
    """
    declared: Sequence[str] = detector.check_ids
    try:
        output = detector.run(snapshot, context)
    except Exception:  # noqa: BLE001 - falha do detector é cobertura, não crash da auditoria
        return DetectorOutput(
            tuple(CheckResult(c, CheckState.FAILED, CheckError.COLLECTION_ERROR) for c in declared)
        )
    if not isinstance(output, DetectorOutput):
        return DetectorOutput(
            tuple(CheckResult(c, CheckState.FAILED, CheckError.INVALID_RESULT) for c in declared)
        )
    produced: dict[str, list[CheckResult]] = {}
    for check in output.checks:
        if isinstance(check, CheckResult):
            produced.setdefault(check.check_id, []).append(check)
    checks = []
    for check_id in declared:
        results = produced.get(check_id, [])
        if len(results) == 1:
            checks.append(results[0])
        else:
            checks.append(CheckResult(check_id, CheckState.FAILED, CheckError.INVALID_RESULT))
    findings = tuple(f for f in output.findings if isinstance(f, Finding))
    return DetectorOutput(tuple(checks), findings)
