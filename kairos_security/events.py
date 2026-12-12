"""Catálogo versionado de eventos de segurança e emissão correlacionada.

Contrato (plano-mestre da Fase 2, "Eventos e evidências" e E1.6):

- Todo evento tem ``schema_version``, ``event_id`` único, horário UTC,
  componente, ação, decisão, resultado, justificativa curta e as revisões de
  política/configuração aplicáveis. ``schema_version`` versiona o formato do
  registro; as revisões descrevem o que estava aplicado — nunca se confundem.
- Correlação (sessão, projeto, tarefa, tarefa-pai) só pode ser nula em eventos
  que o catálogo declara globais. Evento vinculado sem contexto não é gravado:
  devolve ``unbound`` e conta como degradação.
- Inaplicabilidade de decisão/revisão é declarada pelo tipo do evento. Falha de
  coleta de revisão é o valor explícito ``unknown``, nunca ``not_applicable``.
- Não há campo de texto livre. Justificativa é um código do catálogo; alvo é
  uma referência estrutural sem barras (nunca caminho); chamadas de ferramenta
  guardam ``tool_call_id`` e um digest com chave local dos argumentos, nunca os
  argumentos. Valores com forma de segredo são recusados.
- Falha de gravação é um resultado (``failed``/``storage_full``), nunca uma
  exceção para o chamador nem silêncio: ``degradation_snapshot()`` expõe a
  contagem por processo.
"""

from __future__ import annotations

import hashlib
import json
import os
import re
import threading
import time
import uuid
from collections.abc import Callable, Iterator, Mapping
from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass, field, replace
from datetime import UTC, datetime
from pathlib import Path
from types import MappingProxyType
from typing import Any, Literal

__all__ = [
    "CATALOG",
    "SCHEMA_VERSION",
    "EmitOutcome",
    "EventSpec",
    "SecurityContext",
    "config_revision",
    "current_context",
    "default_home",
    "degradation_snapshot",
    "emit_security_event",
    "load_security_events",
    "looks_secret",
    "project_ref",
    "read_security_events",
    "security_context",
    "valid_project_id",
]

SCHEMA_VERSION = 1

Correlation = Literal["global", "session", "task"]
Decision = Literal["deny", "not_applicable"]


@dataclass(frozen=True, slots=True)
class EventSpec:
    component: str
    action: str
    correlation: Correlation
    decision: Decision
    results: frozenset[str]
    reasons: frozenset[str]
    #: Revisões que se aplicam a este tipo; as demais são ``not_applicable``.
    revisions: frozenset[str] = frozenset()
    #: Evento de chamada de ferramenta: exige ``tool_call_id`` e ``tool_ref``.
    tool: bool = False
    #: Evento global que aparece na linha do tempo de qualquer projeto.
    timeline: bool = False
    #: Conta como negação para as regras de suspeita.
    denial: bool = False


_DENIED = frozenset({"denied"})
_BOTH = frozenset({"policy", "config"})

#: Tipos marcados "emissor pendente" existem para que o produtor (em arquivo de
#: outra frente) emita no formato canônico; ver docs/registros.md.
CATALOG: Mapping[str, EventSpec] = MappingProxyType(
    {
        "tool.denied": EventSpec(
            "tools",
            "tool_call",
            "task",
            "deny",
            _DENIED,
            frozenset({"workspace_isolation_unproven", "native_override_refused"}),
            _BOTH,
            tool=True,
            denial=True,
        ),
        "workspace.denied": EventSpec(
            "workspace",
            "file_access",
            "task",
            "deny",
            _DENIED,
            frozenset(
                {
                    "outside_root",
                    "protected_location",
                    "link_or_special_file",
                    "not_traversable",
                    "root_refused",
                    "workspace_closed",
                }
            ),
            _BOTH,
            denial=True,
        ),
        "protected_chat.ingress_denied": EventSpec(
            "protected_chat",
            "ingress",
            "global",
            "deny",
            _DENIED,
            frozenset(
                {
                    "session_cookie_invalid",
                    "transport_mismatch",
                    "origin_mismatch",
                    "unknown_session",
                    "session_switch",
                }
            ),
            frozenset({"config"}),
            denial=True,
        ),
        "protected_chat.grant_denied": EventSpec(
            "protected_chat",
            "approval",
            "session",
            "deny",
            _DENIED,
            frozenset({"approval_refused", "catalog_scope_mismatch"}),
            frozenset({"config"}),
            denial=True,
        ),
        "inbound.signature_denied": EventSpec(
            "gateway",
            "inbound_auth",
            "global",
            "deny",
            _DENIED,
            frozenset({"signature_invalid", "token_invalid"}),
            frozenset({"config"}),
            denial=True,
        ),
        "inbound.sender_denied": EventSpec(
            "gateway",
            "inbound_sender",
            "global",
            "deny",
            _DENIED,
            frozenset({"sender_not_allowed"}),
            frozenset({"config"}),
            denial=True,
        ),
        # Emissor pendente: fronteira Docker/sandbox (kairos_runtime).
        "sandbox.denied": EventSpec(
            "runtime",
            "sandbox_boundary",
            "task",
            "deny",
            _DENIED,
            frozenset({"attestation_mismatch", "escape_attempt"}),
            _BOTH,
            denial=True,
        ),
        # Emissor pendente: autenticação HTTP geral (kairos_web/server.py).
        "auth.denied": EventSpec(
            "web",
            "authentication",
            "global",
            "deny",
            _DENIED,
            frozenset({"session_token_invalid", "origin_mismatch", "csrf_mismatch"}),
            frozenset({"config"}),
            denial=True,
        ),
        # Emissor pendente: coleta de auditoria (kairos_security/service.py).
        "audit.collection_failed": EventSpec(
            "security",
            "audit_collection",
            "task",
            "not_applicable",
            frozenset({"failed"}),
            frozenset({"detector_failed", "coverage_lost", "target_unavailable"}),
            _BOTH,
        ),
        # Emissores pendentes: mudança de política/credencial/skill.
        "policy.changed": EventSpec(
            "security",
            "policy_change",
            "global",
            "not_applicable",
            frozenset({"changed"}),
            frozenset({"policy_updated", "exception_approved", "exception_revoked"}),
            frozenset({"policy"}),
            timeline=True,
        ),
        "credential.changed": EventSpec(
            "security",
            "credential_change",
            "global",
            "not_applicable",
            frozenset({"changed"}),
            frozenset({"added", "rotated", "removed"}),
            timeline=True,
        ),
        "skill.changed": EventSpec(
            "skills",
            "skill_change",
            "global",
            "not_applicable",
            frozenset({"changed"}),
            frozenset({"installed", "updated", "removed"}),
            frozenset({"config"}),
            timeline=True,
        ),
        "retention.discard_scheduled": EventSpec(
            "security_journal",
            "retention",
            "global",
            "not_applicable",
            frozenset({"scheduled"}),
            frozenset({"age", "storage_pressure"}),
        ),
        "retention.discarded": EventSpec(
            "security_journal",
            "retention",
            "global",
            "not_applicable",
            frozenset({"discarded"}),
            frozenset({"age", "storage_pressure"}),
        ),
        "retention.hold_placed": EventSpec(
            "security_journal",
            "incident_hold",
            "global",
            "not_applicable",
            frozenset({"placed"}),
            frozenset({"incident"}),
            timeline=True,
        ),
        "retention.hold_released": EventSpec(
            "security_journal",
            "incident_hold",
            "global",
            "not_applicable",
            frozenset({"released"}),
            frozenset({"incident"}),
            timeline=True,
        ),
    }
)

# -- sanitização estrutural ------------------------------------------------

_SESSION = re.compile(r"[A-Za-z0-9_.:-]{1,128}")
_PROJECT = re.compile(r"[A-Za-z0-9_.:-]{1,128}")
_REVISION = re.compile(r"[A-Za-z0-9_.:+-]{1,64}")
_TARGET = re.compile(r"[a-z][a-z0-9_]{0,31}(?::[A-Za-z0-9_.-]{1,64})?")
_TOOL = re.compile(r"[A-Za-z][A-Za-z0-9_.-]{0,63}")
_ARG_KEY = re.compile(r"[A-Za-z_][A-Za-z0-9_]{0,31}")
_SECRET_PREFIX = re.compile(
    r"(?<![A-Za-z0-9])(?:sk-|sk_|rk_|pk_live|ghp_|gho_|ghs_|ghu_|github_pat_|glpat-|xox[abposr]-|AKIA|ASIA|AIza"
    r"|-----BEGIN|eyJ[A-Za-z0-9_-]{8,}\.)"
)
_LONG_RUN = re.compile(r"[A-Za-z0-9+/=_-]{32,}")
_MAX_ARG_KEYS = 16


def looks_secret(value: str) -> bool:
    """Forma de credencial: prefixo conhecido ou sequência longa de alta entropia."""
    if _SECRET_PREFIX.search(value):
        return True
    for run in _LONG_RUN.findall(value):
        classes = (
            any(c.islower() for c in run),
            any(c.isupper() for c in run),
            any(c.isdigit() for c in run),
        )
        if all(classes):
            return True
    return False


def _token(value: object, pattern: re.Pattern[str], what: str) -> str:
    if not isinstance(value, str) or not pattern.fullmatch(value) or looks_secret(value):
        raise ValueError(f"{what} inválido")
    return value


def _optional(value: object, pattern: re.Pattern[str], what: str) -> str | None:
    return None if value is None else _token(value, pattern, what)


# -- contexto de correlação -------------------------------------------------


def valid_project_id(value: object) -> bool:
    """Identificador de projeto aceito pelo catálogo (sem prosa, caminho ou segredo)."""
    return isinstance(value, str) and bool(_PROJECT.fullmatch(value)) and not looks_secret(value)


def project_ref(label: str) -> str:
    """Identificador de projeto a partir de um rótulo exibível.

    Rótulos com espaços ou acentos poderiam carregar prosa; viram um digest
    estável. Rótulos que já são identificadores seguros ficam como estão.
    """
    if not isinstance(label, str) or not label:
        raise ValueError("rótulo de projeto inválido")
    if _PROJECT.fullmatch(label) and not looks_secret(label):
        return label
    return "label-" + hashlib.sha256(label.encode("utf-8")).hexdigest()[:16]


def default_home() -> Path:
    """``$KAIROS_HOME`` ou ``~/.kairos``, como a camada de estado."""
    home = os.environ.get("KAIROS_HOME")
    return Path(home).expanduser() if home else Path.home() / ".kairos"


@dataclass(frozen=True, slots=True, kw_only=True)
class SecurityContext:
    """Correlação de uma tarefa/turno, fixada pelo backend antes da execução.

    As revisões não têm padrão: quem abre o contexto declara o que estava
    aplicado, ou ``"unknown"`` explicitamente.
    """

    home: Path
    session_id: str
    project_id: str
    policy_revision: str
    config_revision: str
    task_id: str | None = None
    parent_task_id: str | None = None

    def __post_init__(self) -> None:
        if not isinstance(self.home, Path):
            raise ValueError("home inválido")
        _token(self.session_id, _SESSION, "session_id")
        _token(self.project_id, _PROJECT, "project_id")
        _optional(self.task_id, _SESSION, "task_id")
        _optional(self.parent_task_id, _SESSION, "parent_task_id")
        _token(self.policy_revision, _REVISION, "policy_revision")
        _token(self.config_revision, _REVISION, "config_revision")

    def child(self, task_id: str) -> SecurityContext:
        """Subtarefa: mesma sessão/projeto, pai = tarefa atual."""
        if self.task_id is None:
            raise ValueError("contexto sem tarefa não tem filhos")
        return replace(self, task_id=task_id, parent_task_id=self.task_id)


_current: ContextVar[SecurityContext | None] = ContextVar("kairos_security_context", default=None)


@contextmanager
def security_context(context: SecurityContext) -> Iterator[SecurityContext]:
    if not isinstance(context, SecurityContext):
        raise TypeError("SecurityContext esperado")
    token = _current.set(context)
    try:
        yield context
    finally:
        _current.reset(token)


def current_context() -> SecurityContext | None:
    return _current.get()


def config_revision(home: Path) -> str:
    """Revisão do ``config.yaml`` aplicado: digest, ``absent`` ou ``unknown``."""
    from kairos_filesystem.config import read_config_text

    try:
        text = read_config_text(Path(home))
    except ValueError:
        return "unknown"
    if text is None:
        return "absent"
    return "cfg-" + hashlib.sha256(text.encode("utf-8")).hexdigest()[:16]


# -- degradação ---------------------------------------------------------------

Status = Literal["written", "rejected", "unbound", "failed", "storage_full", "suppressed"]


@dataclass(frozen=True, slots=True)
class EmitOutcome:
    status: Status
    event_id: str | None = None
    detail: str | None = None

    @property
    def ok(self) -> bool:
        return self.status == "written"


@dataclass
class _Degradation:
    lock: threading.Lock = field(default_factory=threading.Lock)
    counts: dict[str, int] = field(
        default_factory=lambda: dict.fromkeys(
            ("written", "rejected", "unbound", "failed", "storage_full", "suppressed"), 0
        )
    )
    last_failure: str | None = None
    last_failure_at: str | None = None


_degradation = _Degradation()


def _settle(outcome: EmitOutcome) -> EmitOutcome:
    with _degradation.lock:
        _degradation.counts[outcome.status] += 1
        if not outcome.ok:
            _degradation.last_failure = outcome.status
            _degradation.last_failure_at = _timestamp(datetime.now(UTC))
    return outcome


def degradation_snapshot() -> dict[str, Any]:
    """Contagem de emissões por resultado neste processo; não-``written`` é degradação."""
    with _degradation.lock:
        snapshot: dict[str, Any] = dict(_degradation.counts)
        snapshot["last_failure"] = _degradation.last_failure
        snapshot["last_failure_at"] = _degradation.last_failure_at
        snapshot["degraded"] = _degradation.last_failure is not None
    return snapshot


# -- limite de eventos globais -------------------------------------------------

#: Negações globais vêm de tráfego não autenticado (cookie inválido, assinatura
#: de webhook). Sem limite, um cliente qualquer encheria o teto do diário e as
#: negações vinculadas legítimas passariam a ser recusadas. O excedente vira
#: ``suppressed`` (contado em ``degradation_snapshot``), não perda silenciosa.
GLOBAL_DENIALS_PER_MINUTE = 60
_admission_lock = threading.Lock()
_admission: dict[tuple[str, str, str], list[float]] = {}


def _admit_global(code: str, reason: object, target: object) -> bool:
    key = (code, str(reason)[:64], str(target)[:96])
    now = time.monotonic()
    with _admission_lock:
        if len(_admission) > 1024:
            _admission.clear()
        recent = [moment for moment in _admission.get(key, ()) if now - moment < 60]
        if len(recent) >= GLOBAL_DENIALS_PER_MINUTE:
            _admission[key] = recent
            return False
        recent.append(now)
        _admission[key] = recent
        return True


# -- emissão -------------------------------------------------------------------


def _timestamp(moment: datetime) -> str:
    if moment.tzinfo is None or moment.utcoffset() is None:
        raise ValueError("horário sem fuso")
    return moment.astimezone(UTC).isoformat(timespec="microseconds").replace("+00:00", "Z")


def _tool_reference(home: Path, name: object, arguments: object) -> dict[str, Any]:
    from kairos_observability.security_journal import reference_digest

    tool = _token(name, _TOOL, "tool_name")
    if arguments is None:
        arguments = {}
    if not isinstance(arguments, dict):
        raise ValueError("tool_arguments inválido")
    keys = sorted(
        key
        for key in arguments
        if isinstance(key, str) and _ARG_KEY.fullmatch(key) and not looks_secret(key)
    )[:_MAX_ARG_KEYS]
    try:
        canonical = json.loads(json.dumps(arguments, sort_keys=True, default=repr))
    except (TypeError, ValueError, RecursionError):
        raise ValueError("tool_arguments inválido") from None
    return {
        "tool": tool,
        "arg_keys": keys,
        "arg_count": len(arguments),
        "args_digest": reference_digest(home, {"tool": tool, "arguments": canonical}),
    }


def _revision_value(
    name: str,
    spec: EventSpec,
    explicit: Mapping[str, str],
    context: SecurityContext | None,
    home: Path,
) -> str:
    if name not in spec.revisions:
        if name in explicit:
            raise ValueError(f"{name}_revision não se aplica")
        return "not_applicable"
    if name in explicit:
        return _token(explicit[name], _REVISION, f"{name}_revision")
    if context is not None and spec.correlation != "global":
        return getattr(context, f"{name}_revision")
    if name == "config":
        return config_revision(home)
    raise ValueError(f"{name}_revision ausente")


def emit_security_event(
    code: str,
    *,
    result: str,
    reason: str,
    target_ref: str,
    context: SecurityContext | None = None,
    home: Path | None = None,
    tool_call_id: str | None = None,
    tool_name: str | None = None,
    tool_arguments: object = None,
    revisions: Mapping[str, str] | None = None,
    clock: Callable[[], datetime] | None = None,
    policy: Any = None,
) -> EmitOutcome:
    """Valida e grava um evento. **Nunca levanta**: o resultado é explícito."""
    from kairos_observability.security_journal import (
        StorageFull,
        append_line,
        load_retention_policy,
    )

    try:
        spec = CATALOG.get(code) if isinstance(code, str) else None
        if spec is None:
            return _settle(EmitOutcome("rejected", detail="unknown_code"))
        bound = context if context is not None else _current.get()
        if spec.correlation != "global" and bound is None:
            return _settle(EmitOutcome("unbound", detail="missing_correlation"))
        if (
            spec.correlation == "global"
            and spec.denial
            and not _admit_global(code, reason, target_ref)
        ):
            return _settle(EmitOutcome("suppressed", detail="rate_limited"))
        if spec.correlation != "global":
            target_home = bound.home
        elif home is not None:
            target_home = Path(home)
        else:
            target_home = bound.home if bound is not None else default_home()
        try:
            record = _build(
                spec,
                code,
                bound,
                target_home,
                result=result,
                reason=reason,
                target_ref=target_ref,
                revisions=revisions,
                clock=clock,
                tool_call_id=tool_call_id,
                tool_name=tool_name,
                tool_arguments=tool_arguments,
            )
        except (ValueError, TypeError) as exc:
            return _settle(EmitOutcome("rejected", detail=_detail(exc)))
        line = (json.dumps(record, separators=(",", ":"), ensure_ascii=False) + "\n").encode()
        moment = datetime.fromisoformat(record["timestamp"])
        try:
            applied = policy if policy is not None else load_retention_policy(target_home)
            append_line(target_home, moment.date(), line, policy=applied)
        except StorageFull:
            return _settle(EmitOutcome("storage_full", detail="ceiling_reached"))
        return _settle(EmitOutcome("written", event_id=record["event_id"]))
    except (OSError, ValueError, TypeError, RecursionError):
        return _settle(EmitOutcome("failed", detail="write_failed"))


def _detail(exc: BaseException) -> str:
    # Mensagens internas são fixas; nunca contêm o valor recusado.
    return str(exc)[:64]


def _build(
    spec: EventSpec,
    code: str,
    bound: SecurityContext | None,
    home: Path,
    *,
    result: object,
    reason: object,
    target_ref: object,
    revisions: Mapping[str, str] | None,
    clock: Callable[[], datetime] | None,
    tool_call_id: object,
    tool_name: object,
    tool_arguments: object,
) -> dict[str, Any]:
    if result not in spec.results:
        raise ValueError("result fora do catálogo")
    if reason not in spec.reasons:
        raise ValueError("reason fora do catálogo")
    target = _token(target_ref, _TARGET, "target_ref")
    explicit = dict(revisions or {})
    if set(explicit) - {"policy", "config"}:
        raise ValueError("revisão desconhecida")
    if spec.correlation == "task" and (bound is None or bound.task_id is None):
        raise ValueError("task_id ausente")
    correlated = bound if spec.correlation != "global" else None
    clock = clock or (lambda: datetime.now(UTC))
    record: dict[str, Any] = {
        "schema_version": SCHEMA_VERSION,
        "event_id": uuid.uuid4().hex,
        "timestamp": _timestamp(clock()),
        "code": code,
        "component": spec.component,
        "action": spec.action,
        "session_id": correlated.session_id if correlated else None,
        "project_id": correlated.project_id if correlated else None,
        "task_id": correlated.task_id if correlated else None,
        "parent_task_id": correlated.parent_task_id if correlated else None,
        "target_ref": target,
        "policy_decision": spec.decision,
        "result": result,
        "reason": reason,
        "policy_revision": _revision_value("policy", spec, explicit, bound, home),
        "config_revision": _revision_value("config", spec, explicit, bound, home),
    }
    if spec.tool:
        record["tool_call_id"] = _token(tool_call_id, _SESSION, "tool_call_id")
        record["tool_ref"] = _tool_reference(home, tool_name, tool_arguments)
    elif any(value is not None for value in (tool_call_id, tool_name, tool_arguments)):
        raise ValueError("campos de ferramenta em evento que não é de ferramenta")
    _validate(record)
    return record


# -- leitura ------------------------------------------------------------------

_COMMON_V1 = frozenset(
    {
        "schema_version",
        "event_id",
        "timestamp",
        "code",
        "component",
        "action",
        "session_id",
        "project_id",
        "task_id",
        "parent_task_id",
        "target_ref",
        "policy_decision",
        "result",
        "reason",
        "policy_revision",
        "config_revision",
    }
)
_TOOL_V1 = frozenset({"tool_call_id", "tool_ref"})
_EVENT_ID = re.compile(r"[0-9a-f]{32}")
_DIGEST = re.compile(r"[0-9a-f]{32}")


def _validate(record: Mapping[str, Any]) -> None:
    """Valida um registro v1 inteiro; usado na escrita e na leitura."""
    if not isinstance(record, Mapping) or record.get("schema_version") != SCHEMA_VERSION:
        raise ValueError("versão de schema desconhecida")
    code = record.get("code")
    spec = CATALOG.get(code) if isinstance(code, str) else None
    if spec is None:
        raise ValueError("código desconhecido")
    expected = _COMMON_V1 | (_TOOL_V1 if spec.tool else frozenset())
    if set(record) != expected:
        raise ValueError("campos divergentes do schema")
    if not isinstance(record["event_id"], str) or not _EVENT_ID.fullmatch(record["event_id"]):
        raise ValueError("event_id inválido")
    timestamp = record["timestamp"]
    if not isinstance(timestamp, str) or len(timestamp) > 40 or not timestamp.endswith("Z"):
        raise ValueError("timestamp inválido")
    parsed = datetime.fromisoformat(timestamp)
    if parsed.utcoffset() != UTC.utcoffset(None):
        raise ValueError("timestamp fora de UTC")
    if (record["component"], record["action"]) != (spec.component, spec.action):
        raise ValueError("componente divergente do catálogo")
    if record["policy_decision"] != spec.decision:
        raise ValueError("decisão divergente do catálogo")
    if record["result"] not in spec.results or record["reason"] not in spec.reasons:
        raise ValueError("resultado fora do catálogo")
    _token(record["target_ref"], _TARGET, "target_ref")
    _validate_correlation(spec, record)
    _validate_revisions(spec, record)
    if spec.tool:
        _token(record["tool_call_id"], _SESSION, "tool_call_id")
        _validate_tool_ref(record["tool_ref"])


def _validate_correlation(spec: EventSpec, record: Mapping[str, Any]) -> None:
    if spec.correlation == "global":
        names = ("session_id", "project_id", "task_id", "parent_task_id")
        if any(record[name] is not None for name in names):
            raise ValueError("evento global com correlação")
        return
    _token(record["session_id"], _SESSION, "session_id")
    _token(record["project_id"], _PROJECT, "project_id")
    if spec.correlation == "task":
        _token(record["task_id"], _SESSION, "task_id")
    else:
        _optional(record["task_id"], _SESSION, "task_id")
    _optional(record["parent_task_id"], _SESSION, "parent_task_id")


def _validate_revisions(spec: EventSpec, record: Mapping[str, Any]) -> None:
    for name in ("policy", "config"):
        value = record[f"{name}_revision"]
        if name in spec.revisions:
            if value == "not_applicable":
                raise ValueError("revisão aplicável marcada como inaplicável")
            _token(value, _REVISION, f"{name}_revision")
        elif value != "not_applicable":
            raise ValueError("revisão inaplicável preenchida")


def _validate_tool_ref(reference: object) -> None:
    if (
        not isinstance(reference, Mapping)
        or set(reference) != {"tool", "arg_keys", "arg_count", "args_digest"}
        or not isinstance(reference["arg_keys"], list)
        or len(reference["arg_keys"]) > _MAX_ARG_KEYS
        or type(reference["arg_count"]) is not int
        or not 0 <= reference["arg_count"] <= 10_000
        or not isinstance(reference["args_digest"], str)
        or not _DIGEST.fullmatch(reference["args_digest"])
    ):
        raise ValueError("tool_ref inválido")
    _token(reference["tool"], _TOOL, "tool")
    for key in reference["arg_keys"]:
        _token(key, _ARG_KEY, "arg_key")


def _unique(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
    result: dict[str, Any] = {}
    for key, value in pairs:
        if key in result:
            raise ValueError("campo duplicado")
        result[key] = value
    return result


def load_security_events(home: Path) -> tuple[str, list[dict[str, Any]], str | None]:
    """Todos os eventos válidos, do mais antigo ao mais novo; somente leitura.

    Estados: ``ready``, ``unavailable`` (nunca criado) ou ``error``. Um registro
    inválido, de versão desconhecida ou com ``event_id`` repetido invalida a
    leitura inteira — investigação sobre diário adulterado não é confiável.
    """
    from kairos_observability.security_journal import MAX_LINE_BYTES, read_segments

    try:
        segments = read_segments(Path(home))
    except FileNotFoundError:
        return "unavailable", [], None
    except (ValueError, TypeError):
        return "error", [], "invalid_journal"
    except OSError:
        return "error", [], "read_failed"
    events: list[dict[str, Any]] = []
    seen: set[str] = set()
    try:
        for day, body in segments:
            for line in body.splitlines(keepends=True):
                if len(line) > MAX_LINE_BYTES or not line.endswith(b"\n"):
                    raise ValueError("linha inválida")
                record = json.loads(line.decode("utf-8"), object_pairs_hook=_unique)
                _validate(record)
                if datetime.fromisoformat(record["timestamp"]).date() != day:
                    raise ValueError("evento fora do segmento do dia")
                if record["event_id"] in seen:
                    raise ValueError("event_id repetido")
                seen.add(record["event_id"])
                events.append(record)
    except (ValueError, TypeError, RecursionError, UnicodeDecodeError):
        return "error", [], "invalid_journal"
    events.sort(key=lambda event: event["timestamp"])
    return "ready", events, None


def _moment(value: datetime | None) -> str | None:
    return None if value is None else _timestamp(value)


def read_security_events(
    home: Path,
    *,
    limit: int = 200,
    project_id: str | None = None,
    since: datetime | None = None,
    until: datetime | None = None,
    codes: frozenset[str] | None = None,
) -> dict[str, Any]:
    """Eventos mais recentes primeiro, filtrados; não cria arquivos."""

    def response(state: str, items=None, error=None) -> dict[str, Any]:
        payload: dict[str, Any] = {
            "state": state,
            "events": items or [],
            "source": "security-events",
        }
        if error is not None:
            payload["error"] = error
        return payload

    try:
        if type(limit) is not int or not 1 <= limit <= 5000:
            raise ValueError
        if project_id is not None:
            _token(project_id, _PROJECT, "project_id")
        lower, upper = _moment(since), _moment(until)
        if codes is not None and not set(codes) <= set(CATALOG):
            raise ValueError
    except (ValueError, TypeError):
        return response("error", error="invalid_filters")
    state, events, error = load_security_events(home)
    if state != "ready":
        return response(state, error=error)
    matching = [
        event
        for event in reversed(events)
        if (project_id is None or event["project_id"] == project_id)
        and (lower is None or event["timestamp"] >= lower)
        and (upper is None or event["timestamp"] <= upper)
        and (codes is None or event["code"] in codes)
    ]
    return response("ready", matching[:limit])
