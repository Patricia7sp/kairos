"""Monitor de auditoria do cron (E1.7): alerta por mudança, nunca por relógio.

Plano-mestre da Fase 2, seção "E1.7 Cron e alertas sem ruído". A fonte é o
resultado **estruturado** do ``AuditService`` (E1.5) — não o ``run_script``
genérico. A decisão é ``evaluate_audit_change(previous, current)``:

- A normalização (``AuditSummary``) exclui horário e duração e inclui a base
  da política (perfil e versões, limiar), o desfecho, a cobertura por check
  (com a versão do detector) e os achados abertos.
- Achado novo, agravado ou reincidente → alerta. Falha da coleta (crash,
  interrupção, autoridade negada, serviço ausente) → alerta na transição.
  Perda de cobertura → alerta.
- **Ausência causada por falha nunca resolve um achado.** Resolver exige
  nova evidência válida com cobertura completa, sobre a mesma base de
  política e as mesmas versões de detector.
- O mesmo relatório com outro horário/duração → sem alerta e sem LLM.

Granularidade: um ``SecurityReport`` traz fingerprints e o ``AuditRun`` traz,
por achado, uma ``ref`` sanitizada (E1.5); a comparação é por achado. Execuções
antigas sem a identificação, ou acima do teto do E1.5 (``findings: None``),
caem na comparação por contagem (``granularity="counts"``), em que uma troca de
achado dentro da mesma severidade não é distinguível. O resumo volta a ser por
achado assim que nenhum achado aberto ficar sem identificação.
"""

from __future__ import annotations

import hashlib
import hmac
import logging
import re
from collections.abc import Mapping
from dataclasses import dataclass, field, replace
from datetime import UTC, datetime, timedelta
from typing import Any

from kairos_security.profiles import SERVICE_PROFILE_NAMES

__all__ = [
    "MAX_STALL_SECONDS",
    "MONITOR_TYPE",
    "PROPOSALS",
    "REGISTRATION_STALE",
    "STALLED",
    "STATE_INVALID",
    "AuditActivationRequired",
    "AuditBackend",
    "AuditChange",
    "AuditFailure",
    "AuditSummary",
    "activate_security_audit_job",
    "audit_security_context",
    "collect_audit",
    "configured_audit_backend",
    "create_security_audit_job",
    "default_security_state",
    "emit_audit_events",
    "emit_monitor_change",
    "evaluate_audit_change",
    "latest_due",
    "occurrence_key",
    "render_alert_block",
    "security_status",
    "stall_after_seconds",
    "validate_security_monitor",
    "validate_security_state",
]

logger = logging.getLogger(__name__)

MONITOR_TYPE = "security_audit"
#: Desempacotado de ``SERVICE_PROFILE_NAMES``: anunciar outro perfil sem ligar este
#: consumidor falha na importação, em vez de o anúncio mentir.
(_PROFILE,) = SERVICE_PROFILE_NAMES
#: Do mais grave ao menos grave.
_SEVERITIES = ("critical", "high", "medium", "low", "info")
_RANK = {severity: len(_SEVERITIES) - i for i, severity in enumerate(_SEVERITIES)}
_OUTCOME_RANK = {"pass": 0, "unknown": 1, "fail": 2}
_OK_CHECK = ("completed", "not_applicable")
#: Teto de achados rastreados por fingerprint; acima disso, a comparação
#: degrada explicitamente para contagem.
MAX_TRACKED = 1024
_CODE = re.compile(r"[a-z][a-z0-9_]{0,63}")
_IDENT = re.compile(r"[A-Za-z0-9_.:-]{1,128}")
_PROJECT = re.compile(r"[a-f0-9]{8}-[a-f0-9]{4}-4[a-f0-9]{3}-[89ab][a-f0-9]{3}-[a-f0-9]{12}")
_REVISION = re.compile(r"(?:[a-f0-9]{40}|[a-f0-9]{64})")
#: Fingerprint do SecurityReport (64) ou ``ref`` do AuditRun (32, E1.5).
_FINGERPRINT = re.compile(r"[a-f0-9]{64}|[a-f0-9]{32}")
#: Estado persistido do monitor ilegível: erro do job, isolado dos demais.
STATE_INVALID = "audit_state_invalid"
#: Espera por vaga/execução em curso acima do teto vira falha com este código.
STALLED = "audit_collection_stalled"
#: Teto da espera: ``min(max(2 cadências, MIN_STALL_SECONDS), MAX_STALL_SECONDS)``.
#: O mínimo evita alarme em agendas curtas; o máximo de 24 h impede que uma
#: agenda semanal ou mensal deixe a vigilância parada por semanas sem aviso.
MIN_STALL_SECONDS = 3600
MAX_STALL_SECONDS = 86400
#: Sobre a coleta de recuperação: contar além disto não informa mais nada.
_MAX_MISSED = 100_000


def _served(profiles: tuple[str, ...]) -> bool:
    """Todos os perfis da agenda são executados pelo AuditService."""
    return all(profile in SERVICE_PROFILE_NAMES for profile in profiles)


#: Agendas propostas. Nascem **desativadas**; ativar exige o grant vigente.
#: ``available`` deriva de ``SERVICE_PROFILES``: a ampla depende de perfis que
#: o AuditService ainda não executa (``dependency_advisories``,
#: ``runtime_config``; D-SEC.E13) e é recusada até lá — rodar o perfil leve sob
#: o nome "ampla" seria alegar cobertura inexistente.
_SCHEDULES: Mapping[str, tuple[Mapping[str, str], tuple[str, ...]]] = {
    "diaria-leve": ({"kind": "cron", "expr": "0 6 * * *"}, (_PROFILE,)),
    "semanal-ampla": (
        {"kind": "cron", "expr": "0 5 * * 1"},
        (_PROFILE, "dependency_advisories", "runtime_config"),
    ),
}
PROPOSALS: Mapping[str, Mapping[str, Any]] = {
    name: {
        "schedule": schedule,
        "profiles": profiles,
        "enabled": False,
        "available": _served(profiles),
    }
    for name, (schedule, profiles) in _SCHEDULES.items()
}

DEFAULT_PROMPT = (
    "A auditoria de segurança agendada detectou uma mudança. Explique ao operador, "
    "em linguagem direta, o que mudou e o que verificar primeiro. Não invente "
    "achados além dos listados no bloco do monitor."
)


class AuditActivationRequired(ValueError):
    """Monitor de auditoria só é ativado com o grant de leitura vigente."""


# -- observação e resumo -------------------------------------------------------


@dataclass(frozen=True)
class AuditFailure:
    """Coleta sem evidência válida. ``code`` é um código fixo, nunca texto bruto."""

    code: str

    def __post_init__(self) -> None:
        if not isinstance(self.code, str) or not _CODE.fullmatch(self.code):
            object.__setattr__(self, "code", "audit_execution_failed")


Coverage = tuple[tuple[str, str, str | None, int | None], ...]


@dataclass(frozen=True)
class AuditSummary:
    """Estado anterior completo e normalizado (sem horário nem duração)."""

    profile: str
    profile_version: int | None
    policy_version: int | None
    threshold: str | None
    execution_state: str
    policy_outcome: str
    coverage: Coverage
    granularity: str
    #: Achados abertos (fingerprint → severidade); só em ``fingerprint``.
    findings: tuple[tuple[str, str], ...] = ()
    #: Achados resolvidos por evidência válida; base da reincidência.
    resolved_findings: tuple[tuple[str, str], ...] = ()
    #: Contagens abertas por severidade (as duas granularidades).
    counts: tuple[tuple[str, int], ...] = ()
    resolved_counts: tuple[tuple[str, int], ...] = ()
    #: Última falha de coleta; ``None`` quando a última coleta foi válida.
    failure: str | None = None

    @property
    def coverage_complete(self) -> bool:
        return bool(self.coverage) and all(state in _OK_CHECK for _, state, _, _ in self.coverage)

    @property
    def basis(self) -> tuple:
        detectors = tuple((cid, version) for cid, _, _, version in self.coverage)
        return (self.profile, self.profile_version, self.policy_version, self.threshold, detectors)

    def to_dict(self) -> dict:
        return {
            "profile": self.profile,
            "profile_version": self.profile_version,
            "policy_version": self.policy_version,
            "threshold": self.threshold,
            "execution_state": self.execution_state,
            "policy_outcome": self.policy_outcome,
            "coverage": [list(item) for item in self.coverage],
            "granularity": self.granularity,
            "findings": [list(item) for item in self.findings],
            "resolved_findings": [list(item) for item in self.resolved_findings],
            "counts": dict(self.counts),
            "resolved_counts": dict(self.resolved_counts),
            "failure": self.failure,
        }

    @classmethod
    def from_dict(cls, data: object) -> AuditSummary:  # noqa: PLR0912 - validação campo a campo
        keys = {
            "profile",
            "profile_version",
            "policy_version",
            "threshold",
            "execution_state",
            "policy_outcome",
            "coverage",
            "granularity",
            "findings",
            "resolved_findings",
            "counts",
            "resolved_counts",
            "failure",
        }
        if not isinstance(data, dict) or set(data) != keys:
            raise ValueError("resumo de auditoria inválido")
        if not isinstance(data["profile"], str) or not _CODE.fullmatch(data["profile"]):
            raise ValueError("perfil inválido")
        for key in ("profile_version", "policy_version"):
            if data[key] is not None and (type(data[key]) is not int or data[key] < 0):
                raise ValueError(f"{key} inválido")
        if data["threshold"] is not None and data["threshold"] not in _SEVERITIES:
            raise ValueError("limiar inválido")
        if data["execution_state"] not in ("completed", "partial", "failed", "none"):
            raise ValueError("estado de execução inválido")
        if data["policy_outcome"] not in _OUTCOME_RANK:
            raise ValueError("desfecho inválido")
        if data["granularity"] not in ("fingerprint", "counts"):
            raise ValueError("granularidade inválida")
        coverage = []
        if not isinstance(data["coverage"], list) or len(data["coverage"]) > 32:
            raise ValueError("cobertura inválida")
        for item in data["coverage"]:
            if not isinstance(item, list) or len(item) != 4:
                raise ValueError("cobertura inválida")
            cid, state, error, version = item
            if (
                not isinstance(cid, str)
                or not _CODE.fullmatch(cid)
                or not isinstance(state, str)
                or not _CODE.fullmatch(state)
                or (
                    error is not None and (not isinstance(error, str) or not _CODE.fullmatch(error))
                )
                or (version is not None and type(version) is not int)
            ):
                raise ValueError("cobertura inválida")
            coverage.append((cid, state, error, version))
        failure = data["failure"]
        if failure is not None and (not isinstance(failure, str) or not _CODE.fullmatch(failure)):
            raise ValueError("falha inválida")
        return cls(
            profile=data["profile"],
            profile_version=data["profile_version"],
            policy_version=data["policy_version"],
            threshold=data["threshold"],
            execution_state=data["execution_state"],
            policy_outcome=data["policy_outcome"],
            coverage=tuple(coverage),
            granularity=data["granularity"],
            findings=_pairs(data["findings"]),
            resolved_findings=_pairs(data["resolved_findings"]),
            counts=_counts(data["counts"]),
            resolved_counts=_counts(data["resolved_counts"]),
            failure=failure,
        )


def _pairs(value: object) -> tuple[tuple[str, str], ...]:
    if not isinstance(value, list) or len(value) > MAX_TRACKED:
        raise ValueError("achados inválidos")
    pairs = {}
    for item in value:
        if (
            not isinstance(item, list)
            or len(item) != 2
            or not isinstance(item[0], str)
            or not _FINGERPRINT.fullmatch(item[0])
            or item[1] not in _SEVERITIES
            or item[0] in pairs
        ):
            raise ValueError("achados inválidos")
        pairs[item[0]] = item[1]
    return tuple(sorted(pairs.items()))


def _counts(value: object) -> tuple[tuple[str, int], ...]:
    if not isinstance(value, dict) or not set(value) <= set(_SEVERITIES):
        raise ValueError("contagens inválidas")
    if not all(type(n) is int and 0 <= n < 2**31 for n in value.values()):
        raise ValueError("contagens inválidas")
    return tuple((s, value[s]) for s in _SEVERITIES if value.get(s))


@dataclass(frozen=True)
class AuditChange:
    alert: bool
    reasons: tuple[str, ...]
    summary: AuditSummary
    new: dict[str, int] = field(default_factory=dict)
    aggravated: dict[str, int] = field(default_factory=dict)
    recurring: dict[str, int] = field(default_factory=dict)
    resolved: dict[str, int] = field(default_factory=dict)
    failure: str | None = None


def _bump(counter: dict[str, int], severity: str, amount: int = 1) -> None:
    if amount > 0:
        counter[severity] = counter.get(severity, 0) + amount


def _count_tuple(counter: Mapping[str, int]) -> tuple[tuple[str, int], ...]:
    return tuple((s, counter[s]) for s in _SEVERITIES if counter.get(s))


def _from_report(report) -> AuditSummary:
    from kairos_security import snapshot as scanner
    from kairos_security.policy import AUDIT_POLICY_VERSION, PROFILE_VERSION, assess_audit

    assessment = assess_audit(report)
    findings: dict[str, str] = {}
    for item in report.findings:
        severity = str(item.severity)
        current = findings.get(item.fingerprint)
        if current is None or _RANK[severity] > _RANK[current]:
            findings[item.fingerprint] = severity
    counts: dict[str, int] = {}
    for severity in findings.values():
        _bump(counts, severity)
    coverage = tuple(
        (
            check.check_id,
            str(check.state),
            None if check.error is None else str(check.error),
            scanner.DETECTOR_VERSIONS.get(check.check_id),
        )
        for check in assessment.checks
    )
    granularity = "fingerprint" if len(findings) <= MAX_TRACKED else "counts"
    return AuditSummary(
        profile=str(report.profile),
        profile_version=PROFILE_VERSION,
        policy_version=AUDIT_POLICY_VERSION,
        threshold=str(assessment.severity_threshold),
        execution_state=str(assessment.execution_state),
        policy_outcome=str(assessment.policy_outcome),
        coverage=coverage,
        granularity=granularity,
        findings=tuple(sorted(findings.items())) if granularity == "fingerprint" else (),
        counts=_count_tuple(counts),
    )


def _from_run(run) -> AuditSummary | AuditFailure:
    """Projeção do ``AuditRun`` do E1.5. Resultado fora do contrato é falha."""
    result = run.result
    if result is None:
        return AuditFailure(run.error_code or f"audit_{run.execution_state}")
    from kairos_security.audit_process import AuditProcessFailed, validate_audit_result

    try:
        # Leitura de resultado persistido: aceita execuções antigas (sem
        # ``findings``, versões anteriores) e recusa o que está fora do contrato.
        validate_audit_result(result, legacy=True)
    except (AuditProcessFailed, KeyError, TypeError):
        return AuditFailure("invalid_result")
    # Execuções anteriores à identificação por achado não têm ``findings``;
    # ``None`` = acima do teto. Nos dois casos, comparação por contagem.
    refs = result.get("findings")
    try:
        identified = None
        if refs is not None and len(refs) == sum(result["counts"].values()):
            identified = _pairs([[item["ref"], item["severity"]] for item in refs])
        # Identificação que não cobre todas as contagens não serve para
        # resolver achado: comparação por contagem.
        coverage = tuple(
            (check["id"], check["state"], check["error"], check["detector_version"])
            for check in result["checks"]
        )
        summary = AuditSummary.from_dict(
            {
                "profile": run.profile,
                "profile_version": result["profile_version"],
                "policy_version": result["policy_version"],
                "threshold": result["threshold"],
                "execution_state": run.execution_state,
                "policy_outcome": run.policy_outcome,
                "coverage": [list(item) for item in coverage],
                "granularity": "counts",
                "findings": [],
                "resolved_findings": [],
                "counts": dict(result["counts"]),
                "resolved_counts": {},
                "failure": None,
            }
        )
    except (KeyError, TypeError, ValueError):
        return AuditFailure("invalid_result")
    if summary.coverage_complete != bool(result.get("coverage_complete")):
        return AuditFailure("invalid_result")
    if identified is not None:
        counts: dict[str, int] = {}
        for _ref, severity in identified:
            _bump(counts, severity)
        summary = replace(
            summary, granularity="fingerprint", findings=identified, counts=_count_tuple(counts)
        )
    return summary


def _observe(current) -> AuditSummary | AuditFailure:
    from kairos_security.models import SecurityReport

    if isinstance(current, AuditFailure | AuditSummary):
        return current
    if isinstance(current, SecurityReport):
        return _from_report(current)
    if getattr(current, "execution_state", None) == "running":
        raise ValueError("auditoria ainda em execução; consulte de novo")
    return _from_run(current)


def _empty(failure: str) -> AuditSummary:
    return AuditSummary(
        profile=_PROFILE,
        profile_version=None,
        policy_version=None,
        threshold=None,
        execution_state="none",
        policy_outcome="unknown",
        coverage=(),
        granularity="counts",
        failure=failure,
    )


def evaluate_audit_change(previous: AuditSummary | None, current) -> AuditChange:  # noqa: PLR0912, PLR0915 - uma decisão, ramos por motivo
    """Compara o estado anterior completo com a observação atual.

    ``current``: ``SecurityReport``, ``AuditRun`` terminal ou ``AuditFailure``.
    """
    observed = _observe(current)
    if isinstance(observed, AuditFailure):
        base = previous if previous is not None else _empty(observed.code)
        alert = previous is None or previous.failure != observed.code
        # Achados, contagens e cobertura ficam como estavam: falha não é evidência.
        return AuditChange(
            alert=alert,
            reasons=("collection_failed",) if alert else (),
            summary=replace(base, failure=observed.code),
            failure=observed.code,
        )

    reasons: list[str] = []
    if previous is not None and previous.failure == STALLED:
        # Fim de um episódio de espera alertado: avisa que a coleta voltou.
        reasons.append("collection_recovered")
    new: dict[str, int] = {}
    aggravated: dict[str, int] = {}
    recurring: dict[str, int] = {}
    resolved: dict[str, int] = {}

    if previous is None or previous.execution_state == "none":
        if observed.counts:
            reasons.append("new_finding")
            new = dict(observed.counts)
        if not observed.coverage_complete:
            reasons.append("coverage_incomplete")
        return AuditChange(
            alert=bool(reasons),
            reasons=tuple(reasons),
            summary=observed,
            new=new,
        )

    same_basis = previous.basis == observed.basis
    if not same_basis:
        reasons.append("policy_changed")

    def checks(summary, states):
        return {cid for cid, state, _, _ in summary.coverage if state in states}

    # Check que estava ``completed`` e deixou de estar (inclusive para
    # ``not_applicable``) perdeu a evidência: é perda de cobertura.
    lost = (checks(previous, _OK_CHECK) - checks(observed, _OK_CHECK)) | (
        checks(previous, ("completed",)) - checks(observed, ("completed",))
    )
    if lost or (previous.coverage_complete and not observed.coverage_complete):
        reasons.append("coverage_lost")
    can_resolve = (
        same_basis
        and observed.coverage_complete
        and observed.execution_state == "completed"
        and not lost
    )
    if _OUTCOME_RANK[observed.policy_outcome] > _OUTCOME_RANK[previous.policy_outcome]:
        reasons.append("policy_degraded")

    by_fingerprint = previous.granularity == observed.granularity == "fingerprint"
    if by_fingerprint:
        before = dict(previous.findings)
        gone = dict(previous.resolved_findings)
        now = dict(observed.findings)
        open_findings = dict(now)
        for fp, severity in now.items():
            if fp in before:
                if _RANK[severity] > _RANK[before[fp]]:
                    _bump(aggravated, severity)
            elif fp in gone:
                _bump(recurring, severity)
                del gone[fp]
            else:
                _bump(new, severity)
        for fp, severity in before.items():
            if fp in now:
                continue
            if can_resolve:
                _bump(resolved, severity)
                gone[fp] = severity
            else:
                open_findings[fp] = severity
        open_counts: dict[str, int] = {}
        for severity in open_findings.values():
            _bump(open_counts, severity)
        if len(gone) > MAX_TRACKED:
            gone = dict(sorted(gone.items())[-MAX_TRACKED:])
        resolved_counts = {}
        for severity in gone.values():
            _bump(resolved_counts, severity)
        summary = replace(
            observed,
            findings=tuple(sorted(open_findings.items())),
            resolved_findings=tuple(sorted(gone.items())),
            counts=_count_tuple(open_counts),
            resolved_counts=_count_tuple(resolved_counts),
        )
    else:
        before = dict(previous.counts)
        pool = dict(previous.resolved_counts)
        now = dict(observed.counts)
        open_counts = {}
        for severity in _SEVERITIES:
            b, c = before.get(severity, 0), now.get(severity, 0)
            if c > b:
                again = min(c - b, pool.get(severity, 0))
                _bump(recurring, severity, again)
                _bump(new, severity, c - b - again)
                if again:
                    pool[severity] -= again
                _bump(open_counts, severity, c)
            elif c < b and can_resolve:
                _bump(resolved, severity, b - c)
                _bump(pool, severity, b - c)
                _bump(open_counts, severity, c)
            else:
                _bump(open_counts, severity, b)
        summary = replace(
            observed,
            granularity="counts",
            findings=(),
            resolved_findings=(),
            counts=_count_tuple(open_counts),
            resolved_counts=_count_tuple(pool),
        )
        identified = dict(observed.counts) if observed.granularity == "fingerprint" else None
        if identified is not None and all(
            open_counts.get(s, 0) <= identified.get(s, 0) for s in _SEVERITIES
        ):
            # Migração de um resumo por contagem: todo achado aberto está
            # identificado agora, então a próxima comparação é por achado.
            summary = replace(
                summary,
                granularity="fingerprint",
                findings=observed.findings,
                counts=observed.counts,
            )

    if not can_resolve and (
        _OUTCOME_RANK[previous.policy_outcome] > _OUTCOME_RANK[summary.policy_outcome]
    ):
        # Sem evidência para resolver, os achados carregados mantêm o desfecho
        # efetivo: uma coleta parcial não "melhora" a política.
        summary = replace(summary, policy_outcome=previous.policy_outcome)
    if new:
        reasons.append("new_finding")
    if aggravated:
        reasons.append("aggravated_finding")
    if recurring:
        reasons.append("recurring_finding")
    return AuditChange(
        alert=bool(reasons),
        reasons=tuple(reasons),
        summary=summary,
        new=new,
        aggravated=aggravated,
        recurring=recurring,
        resolved=resolved,
    )


# -- configuração e estado persistidos ------------------------------------------


def validate_security_monitor(monitor: object) -> dict:
    """Forma estrita. O grant **nunca** é guardado: é resolvido em cada tick."""
    if not isinstance(monitor, dict) or set(monitor) != {
        "type",
        "principal",
        "project",
        "revision",
        "profile",
    }:
        raise ValueError("monitor de auditoria inválido")
    if (
        monitor["type"] != MONITOR_TYPE
        or monitor["profile"] != _PROFILE
        or not _served((monitor["profile"],))
    ):
        raise ValueError("monitor de auditoria inválido")
    principal, project, revision = monitor["principal"], monitor["project"], monitor["revision"]
    if not isinstance(principal, str) or not _IDENT.fullmatch(principal):
        raise ValueError("principal inválido")
    if not isinstance(project, str) or not _PROJECT.fullmatch(project):
        raise ValueError("projeto inválido")
    if not isinstance(revision, str) or not _REVISION.fullmatch(revision):
        raise ValueError("revisão inválida")
    return dict(monitor)


_STATE_KEYS = {
    "summary",
    "last_checked_at",
    "last_changed_at",
    "last_run_id",
    "last_outcome",
    "last_reasons",
    "last_due_at",
    "delay_seconds",
    "missed_occurrences",
    "activation",
    "pending_since",
}
#: Campos acrescentados depois da primeira versão do estado; estados gravados
#: antes deles são lidos com o valor neutro.
_STATE_ADDED = {"activation": None, "pending_since": None}
_OUTCOMES = ("alert", "no_change", "collection_failed", "pending")


def default_security_state() -> dict:
    return {
        "summary": None,
        "last_checked_at": None,
        "last_changed_at": None,
        "last_run_id": None,
        "last_outcome": None,
        "last_reasons": [],
        "last_due_at": None,
        "delay_seconds": None,
        "missed_occurrences": 0,
        "activation": None,
        "pending_since": None,
    }


def _grant_digest(grant: str) -> str:
    return hashlib.sha256(f"kairos-cron-audit-activation\0{grant}".encode()).hexdigest()


def activation_record(grant: str, now: datetime) -> dict:
    """Registro da ativação autorizada: digest do grant revalidado, nunca o grant.

    O tick só coleta com o grant vigente cujo digest bate com este registro.
    """
    return {"grant_digest": _grant_digest(grant), "activated_at": now.isoformat()}


def _iso_or_none(value: object, what: str) -> None:
    """Horário persistido: ``None`` ou ISO 8601 **com fuso** (o tick faz contas)."""
    if value is None:
        return
    if not isinstance(value, str) or len(value) > 40:
        raise ValueError(f"{what} inválido")
    try:
        parsed = datetime.fromisoformat(value)
    except ValueError:
        raise ValueError(f"{what} inválido") from None
    if parsed.tzinfo is None:
        raise ValueError(f"{what} sem fuso")


def _validate_activation(activation: object) -> None:
    if activation is not None and (
        not isinstance(activation, dict)
        or set(activation) != {"grant_digest", "activated_at"}
        or not isinstance(activation["grant_digest"], str)
        or not re.fullmatch(r"[a-f0-9]{64}", activation["grant_digest"])
    ):
        raise ValueError("ativação inválida")
    if activation is not None:
        _iso_or_none(activation["activated_at"], "activated_at")


def validate_security_state(state: object) -> dict:
    if not isinstance(state, dict):
        raise ValueError("estado de monitor de auditoria inválido")
    state = {**_STATE_ADDED, **state}
    if set(state) != _STATE_KEYS:
        raise ValueError("estado de monitor de auditoria inválido")
    _validate_activation(state["activation"])
    _iso_or_none(state["pending_since"], "pending_since")
    if state["summary"] is not None:
        AuditSummary.from_dict(state["summary"])
    for key in ("last_checked_at", "last_changed_at", "last_due_at"):
        _iso_or_none(state[key], key)
    run_id = state["last_run_id"]
    if run_id is not None and (
        not isinstance(run_id, str) or not re.fullmatch(r"run_[a-f0-9]{64}", run_id)
    ):
        raise ValueError("execução inválida")
    if state["last_outcome"] is not None and state["last_outcome"] not in _OUTCOMES:
        raise ValueError("desfecho de monitor inválido")
    reasons = state["last_reasons"]
    if not isinstance(reasons, list) or len(reasons) > 16:
        raise ValueError("motivos inválidos")
    if not all(isinstance(r, str) and _CODE.fullmatch(r) for r in reasons):
        raise ValueError("motivos inválidos")
    delay = state["delay_seconds"]
    if delay is not None and (type(delay) is not int or delay < 0):
        raise ValueError("atraso inválido")
    missed = state["missed_occurrences"]
    if type(missed) is not int or not 0 <= missed <= _MAX_MISSED:
        raise ValueError("ocorrências perdidas inválidas")
    return dict(state)


def security_status(job: dict) -> dict:
    """Projeção de leitura para CLI/API: último estado e próxima execução."""
    if (job.get("monitor") or {}).get("type") != MONITOR_TYPE:
        raise KeyError("agendamento sem monitor de auditoria")
    try:
        state = validate_security_state(job.get("monitor_state") or default_security_state())
        state["state_error"] = None
    except ValueError:
        # Estado corrompido: visível, sem expor o conteúdo bruto do arquivo.
        state = {**default_security_state(), "state_error": STATE_INVALID}
    return {
        "id": job["id"],
        "name": job["name"],
        "enabled": job["enabled"] and not job["paused"],
        "project": job["monitor"]["project"],
        "revision": job["monitor"]["revision"],
        "profile": job["monitor"]["profile"],
        "next_run_at": job.get("next_run_at"),
        **state,
    }


# -- agenda: última ocorrência devida, sem replay ------------------------------


def occurrence_key(job_id: str, due_iso: str) -> str:
    """Chave idempotente por ocorrência, na forma UUIDv4 aceita pelo AuditService."""
    digest = hashlib.sha256(f"kairos-cron-audit\0{job_id}\0{due_iso}".encode()).hexdigest()
    variant = "89ab"[int(digest[16], 16) % 4]
    return f"{digest[:8]}-{digest[8:12]}-4{digest[13:16]}-{variant}{digest[17:20]}-{digest[20:32]}"


def latest_due(schedule: dict, next_run_at: str, now: datetime) -> tuple[datetime, int]:
    """Última ocorrência devida ``<= now`` e quantas anteriores foram puladas.

    Depois de uma suspensão, só a última é coletada: uma fila de coletas
    atrasadas mediria o mesmo alvo várias vezes no mesmo instante.
    """
    due = datetime.fromisoformat(next_run_at).astimezone(UTC)
    if schedule["kind"] == "interval":
        step = timedelta(minutes=schedule["minutes"])
        missed = min(int((now - due) // step), _MAX_MISSED)
        return due + step * missed, missed
    if schedule["kind"] == "cron":
        import croniter

        # ``get_prev`` é estrito; um segundo a mais inclui o horário exato.
        probe = now + timedelta(seconds=1)
        latest = croniter.croniter(schedule["expr"], probe).get_prev(datetime).astimezone(UTC)
        if latest <= due:
            return due, 0
        cursor = croniter.croniter(schedule["expr"], due)
        missed = 0
        while missed < _MAX_MISSED and cursor.get_next(datetime).astimezone(UTC) <= latest:
            missed += 1
        return latest, missed
    return due, 0


def stall_after_seconds(schedule: dict, now: datetime) -> float:
    """Teto da espera: duas cadências, entre o mínimo (1 h) e o máximo (24 h)."""
    cadence = 0.0
    if schedule["kind"] == "interval":
        cadence = schedule["minutes"] * 60.0
    elif schedule["kind"] == "cron":
        import croniter

        cursor = croniter.croniter(schedule["expr"], now)
        first = cursor.get_next(datetime)
        cadence = (cursor.get_next(datetime) - first).total_seconds()
    return min(max(2 * cadence, float(MIN_STALL_SECONDS)), float(MAX_STALL_SECONDS))


# -- coleta pelo AuditService ---------------------------------------------------


@dataclass(frozen=True)
class AuditBackend:
    """Autoridade e serviço de auditoria compostos pelo processo que roda o tick."""

    authority: Any
    service: Any


def configured_audit_backend(
    home, *, process: str = "single"
) -> AuditBackend | AuditFailure | None:
    """Montagem de produção: autoridade e ``AuditService`` da instalação.

    A base é o ``state.db`` do mesmo ``KAIROS_HOME`` do cron. ``None`` sem
    configuração válida (``audit_unavailable``); ``AuditFailure`` com o código
    da recusa quando o processo declarado não pode abrir a autoridade.
    """
    from pathlib import Path

    from kairos_security.audit_composition import AuditCompositionRefused, configured_audit_service
    from kairos_tools.authorization import configured_project_authority

    try:
        service = configured_audit_service(Path(home).absolute() / "state.db", process=process)
    except AuditCompositionRefused as exc:
        return AuditFailure(str(exc))
    authority = configured_project_authority()
    if service is None or authority is None:
        return None
    return AuditBackend(authority=authority, service=service)


def _activated_read_grant(
    authority,
    principal: str,
    project: str,
    revision: str,
    activation_digest: str,
    *,
    lock_timeout: float | None = None,
) -> tuple[str | None, bool]:
    """O grant de leitura vigente **que foi ativado**, pelo digest do registro.

    Devolve ``(grant, havia_outro)``: ``grant`` é ``None`` quando o ativado não
    está mais vigente; ``havia_outro`` diz se existe algum grant vigente — a
    troca de grant exige nova ativação (``audit_activation_stale``), em vez de
    coletar com uma permissão que ninguém revalidou para este job.
    """
    from kairos_tools.audit_store import Clock
    from kairos_tools.authorization import READ_SNAPSHOT, current_grants

    other = False
    with authority.connection(lock_timeout=lock_timeout) as db:
        for row in current_grants(
            db, Clock.read(), principal, project, revision, action=READ_SNAPSHOT
        ):
            if hmac.compare_digest(_grant_digest(row["id"]), activation_digest):
                return row["id"], True
            other = True
    return None, other


#: Cadastro do projeto feito noutra identidade de montagem (outro boot, outro
#: contêiner do broker): a captura recusa até o projeto ser recadastrado.
REGISTRATION_STALE = "audit_project_registration_stale"


def _registration_stale(authority, project: str, *, lock_timeout: float | None = None) -> bool:
    """O cadastro do projeto pertence a outra identidade de montagem?

    A autoridade grava, no cadastro, a identidade do diretório do catálogo
    (boot, namespace de montagem, dispositivo, inode, montagem) e a captura a
    exige igual. Depois de um reboot ou de recriar o contêiner do broker ela
    muda, e toda coleta seria ``authority_denied`` genérico. Esta leitura só
    compara as duas identidades e devolve um booleano: nada do cadastro sai
    daqui. Sem cadastro, ou sem como abrir o catálogo, devolve ``False`` (o
    grant e a captura decidem como antes).
    """
    from contextlib import ExitStack
    from pathlib import Path

    from kairos_filesystem.descriptors import open_directory
    from kairos_tools.authorization import _identity

    with authority.connection(lock_timeout=lock_timeout) as db:
        row = db.execute(
            "SELECT catalog, catalog_identity FROM projects WHERE id=?", (project,)
        ).fetchone()
    if row is None:
        return False
    try:
        with ExitStack() as stack:
            directory, _ = open_directory(stack, Path(row["catalog"]))
            current = _identity(directory)
    except Exception:  # noqa: BLE001 - catálogo inacessível: a captura decide
        return False
    return not hmac.compare_digest(current, row["catalog_identity"])


#: Contenção da vaga única do coletor: não é evidência de falha.
_WAIT_CODES = frozenset({"audit_capacity_unavailable", "audit_storage_busy"})


def collect_audit(backend: AuditBackend | None, monitor: dict, key: str, *, activation_digest: str):
    """Submete pela chave da ocorrência e consulta o resultado.

    Só coleta com o grant ativado (``activation_digest``): grant trocado ⇒
    ``audit_activation_stale``; nenhum grant vigente ⇒ ``authority_denied``.

    Devolve ``(run_id | None, observação)``; a observação é um ``AuditRun``
    terminal, ``AuditFailure`` ou ``None`` (ainda em execução noutro detentor).
    Uma admissão existente nunca reinicia a coleta (contrato do E1.5).
    """
    from kairos_security.service import AuditRunFailed
    from kairos_tools.authorization import AuthorityDenied

    if isinstance(backend, AuditFailure):
        return None, backend
    if backend is None:
        return None, AuditFailure("audit_unavailable")
    principal, project, revision = monitor["principal"], monitor["project"], monitor["revision"]
    run_id = None
    try:
        if _registration_stale(backend.authority, project):
            return None, AuditFailure(REGISTRATION_STALE)
        grant, any_current = _activated_read_grant(
            backend.authority, principal, project, revision, activation_digest
        )
        if grant is None:
            return None, AuditFailure(
                "audit_activation_stale" if any_current else "authority_denied"
            )
        selectors = {"principal": principal, "project": project, "revision": revision}
        # Falha na coleta (``AuditRunFailed``) já traz o código seguro; não há
        # nova tentativa no mesmo tick — reenviar poderia coletar duas vezes
        # quando a admissão nem aconteceu (capacidade, armazenamento).
        run_id = backend.service.submit(**selectors, grant=grant, idempotency_key=key)
        run = backend.service.get(run_id, principal=principal, grant=grant)
    except AuthorityDenied:
        return run_id, AuditFailure("authority_denied")
    except AuditRunFailed as exc:
        if str(exc) in _WAIT_CODES:
            # Vaga ocupada por outra coleta (inclusive uma mais longa que o
            # intervalo): espera, não falha — a mesma ocorrência é tentada de
            # novo no próximo tick, sem alerta falso.
            return run_id, None
        return run_id, AuditFailure(str(exc))
    except Exception:  # noqa: BLE001 - coleta indisponível é falha explícita, sanitizada
        return run_id, AuditFailure("audit_execution_failed")
    if run.execution_state == "running":
        return run_id, None
    return run_id, run


# -- criação e ativação com a autoridade E1.4a ----------------------------------


def _require_read(authority, principal: str, project: str, revision: str, grant: str) -> None:
    with authority.snapshot_access(principal, project, revision, grant):
        pass


def create_security_audit_job(
    store,
    authority,
    *,
    principal: str,
    project: str,
    revision: str,
    grant: str,
    name: str,
    delivery: dict | None,
    prompt: str = DEFAULT_PROMPT,
    schedule: dict | None = None,
    proposal: str | None = None,
    times: int | None = None,
    now: datetime | None = None,
) -> dict:
    """Cria **desativado**; exige o grant de leitura vigente do projeto.

    ``delivery`` é obrigatório (``{"target": "plataforma:destino"}``): sem
    destino, o alerta do monitor ficaria só no histórico e não chegaria a
    ninguém. ``times`` é recusado: esgotar o limite encerraria a agenda e
    também a coleta, deixando o projeto sem vigilância de forma silenciosa.
    """
    from kairos_cron.delivery import validate_delivery

    if not delivery:
        raise ValueError(
            "monitor de auditoria exige destino de entrega (plataforma:destino): "
            "sem ele o alerta não chega a ninguém"
        )
    delivery = validate_delivery(delivery)
    if times is not None:
        raise ValueError(
            "limite de ocorrências não se aplica ao monitor de auditoria: pause ou remova o job"
        )
    if (schedule is None) == (proposal is None):
        raise ValueError("informe uma agenda ou uma proposta")
    if proposal is not None:
        chosen = PROPOSALS.get(proposal)
        if chosen is None:
            raise ValueError("proposta desconhecida")
        if not chosen["available"]:
            raise ValueError("proposta indisponível: perfis amplos ainda não existem no serviço")
        schedule = dict(chosen["schedule"])
    monitor = validate_security_monitor(
        {
            "type": MONITOR_TYPE,
            "principal": principal,
            "project": project,
            "revision": revision,
            "profile": _PROFILE,
        }
    )
    _require_read(authority, principal, project, revision, grant)
    return store.create(
        name=name,
        prompt=prompt,
        schedule=schedule,
        times=times,
        monitor=monitor,
        delivery=delivery,
        now=now,
        paused=True,
        authorized=True,
    )


def activate_security_audit_job(store, authority, job_id: str, *, grant: str) -> dict:
    """Ativação explícita: revalida o grant vigente antes de liberar a agenda."""
    monitor = store.get(job_id).get("monitor") or {}
    if monitor.get("type") != MONITOR_TYPE:
        raise KeyError("agendamento sem monitor de auditoria")
    _require_read(authority, monitor["principal"], monitor["project"], monitor["revision"], grant)
    job = store.set_paused(
        job_id, False, authorized=True, activation=activation_record(grant, datetime.now(UTC))
    )
    emit_monitor_change(store.home, job, "activated")
    return job


# -- eventos E1.6 --------------------------------------------------------------


def audit_security_context(home, job: dict, *, policy_version: int | None = None):
    """Correlação do job no diário de segurança, ou ``None`` se inválida."""
    from pathlib import Path

    from kairos_security.events import SecurityContext, config_revision

    try:
        return SecurityContext(
            home=Path(home),
            session_id="cron-monitor-" + job["id"],
            project_id=job["monitor"]["project"],
            policy_revision=(
                f"audit-policy-{policy_version}" if policy_version is not None else "unknown"
            ),
            config_revision=config_revision(Path(home)),
            task_id="cron-" + job["id"],
        )
    except ValueError:
        logger.warning("evento de auditoria sem correlação válida para o job %s", job["id"])
        return None


def emit_audit_events(home, job: dict, events, *, policy_version: int | None = None) -> None:
    """Grava ``(código, resultado, motivo, contagem)`` correlacionados ao job."""
    from kairos_security.events import emit_security_event

    context = audit_security_context(home, job, policy_version=policy_version)
    if context is None:
        return
    for code, result, reason, count in events:
        outcome = emit_security_event(
            code,
            result=result,
            reason=reason,
            target_ref="cron_job:" + job["id"],
            context=context,
            count=count,
        )
        if not outcome.ok:
            logger.warning("evento de auditoria não gravado: %s", outcome.status)


def emit_monitor_change(home, job: dict, reason: str) -> None:
    """Ativação, pausa ou remoção: a vigilância nunca liga ou desliga sem rastro."""
    emit_audit_events(home, job, [("audit.monitor_changed", "changed", reason, 1)])


# -- bloco do prompt -----------------------------------------------------------


def render_alert_block(change: AuditChange, *, delay_seconds: int, missed: int) -> str:
    """Só códigos e contagens: nada do relatório bruto chega ao modelo."""
    summary = change.summary
    lines = [
        "SECURITY AUDIT MONITOR — mudança detectada",
        "",
        "motivos: " + ", ".join(change.reasons),
        f"desfecho da política: {summary.policy_outcome}; execução: {summary.execution_state}; "
        f"cobertura completa: {'sim' if summary.coverage_complete else 'não'}",
    ]
    for label, counter in (
        ("novos", change.new),
        ("agravados", change.aggravated),
        ("reincidentes", change.recurring),
        ("resolvidos", change.resolved),
    ):
        if counter:
            lines.append(f"{label}: " + ", ".join(f"{s}={n}" for s, n in counter.items()))
    if summary.counts:
        lines.append("abertos: " + ", ".join(f"{s}={n}" for s, n in summary.counts))
    if change.failure:
        lines.append(f"falha da coleta: {change.failure} (nenhum achado foi dado como resolvido)")
    lost = [cid for cid, state, _, _ in summary.coverage if state not in _OK_CHECK]
    if lost:
        lines.append("checks sem cobertura: " + ", ".join(lost))
    if delay_seconds:
        lines.append(f"coleta atrasada {delay_seconds}s; ocorrências puladas sem replay: {missed}")
    return "\n".join(lines)
