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

import atexit
import hashlib
import json
import os
import re
import threading
import uuid
from collections.abc import Callable, Iterator, Mapping
from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass, field, replace
from datetime import UTC, date, datetime, timedelta
from pathlib import Path
from types import MappingProxyType
from typing import Any, Literal, NamedTuple

from kairos_observability.security_journal import ANONYMOUS_SHARE

__all__ = [
    "ANONYMOUS_SHARE",
    "CATALOG",
    "SCHEMA_VERSION",
    "EmitOutcome",
    "EventSpec",
    "LoadedEvents",
    "SecurityContext",
    "config_revision",
    "current_context",
    "default_home",
    "degradation_snapshot",
    "emit_security_event",
    "flush_suppressed",
    "load_security_events",
    "looks_secret",
    "project_ref",
    "read_security_events",
    "reset_degradation",
    "security_context",
    "tool_call_ref",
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
    #: Aplica a cota por minuto dos globais a um evento vinculado, com a sessão
    #: na chave: uma sessão insistente não esgota o diário. O excedente entra no
    #: resumo ``security_journal.suppressed``.
    throttled: bool = False
    #: Orçamento no diário: ``auto`` deriva da correlação; ``summary`` debita
    #: da fatia de resumos do orçamento anônimo; ``retention`` (avisos e
    #: descartes) é o único que pode usar a folga acima do teto; ``web_auth``
    #: tem orçamento próprio, isolado das demais negações anônimas.
    budget: Literal["auto", "summary", "retention", "web_auth"] = "auto"
    #: Cota por minuto contada por motivo, sem distinguir o alvo: o espaço de
    #: alvos (rotas) é grande demais para servir de chave de cota.
    rate_by_reason: bool = False

    @property
    def pool(self) -> str:
        """Origem para o orçamento do diário (ver ``security_journal``)."""
        if self.budget == "retention":
            return "operational"
        if self.budget == "summary":
            return "summary"
        if self.budget == "web_auth":
            return "web_auth"
        if self.correlation == "global" and self.denial:
            return "anonymous"
        return "bound"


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
            # approval_requester_mismatch: remetente autorizado tentou decidir a
            # aprovação pedida por outro usuário (botão inline em grupo).
            frozenset({"sender_not_allowed", "approval_requester_mismatch"}),
            frozenset({"config"}),
            denial=True,
        ),
        # Admissão de turno em sessão vinculada recusada pelo broker: o vínculo
        # persistido dá sessão e projeto, sem depender de contexto de tarefa.
        "runtime.project_denied": EventSpec(
            "runtime",
            "project_binding",
            "session",
            "deny",
            _DENIED,
            frozenset({"grant_unavailable", "export_changed"}),
            frozenset({"config"}),
            denial=True,
            throttled=True,
        ),
        # Delegação de coleta recusada na admissão (E4.2). Correlacionada à
        # sessão do pai do runtime; o objetivo e os grants nunca entram.
        "task.delegation_denied": EventSpec(
            "tasks",
            "delegate",
            "task",
            "deny",
            _DENIED,
            frozenset(
                {
                    "invalid_request",
                    "authority_not_migrated",
                    "capacity_unavailable",
                    "budget_unavailable",
                    "budget_exhausted",
                    "admissions_paused",
                    "tool_denied",
                    "destination_denied",
                    "limit_denied",
                    "limit_unenforceable",
                    "profile_unavailable",
                    "reference_denied",
                    "credential_denied",
                    "recursive_delegation",
                    "delegation_not_granted",
                    "parent_unavailable",
                    "parent_cancelling",
                    "dependency_denied",
                    "grant_unavailable",
                    "generation_changed",
                    "deadline_exceeded",
                }
            ),
            frozenset({"config"}),
            denial=True,
            throttled=True,
        ),
        # Filho admitido cujo efeito ou entrega foi bloqueado: antes de liberar
        # o snapshot, depois dele (revogação) ou na validação da saída.
        "task.delegation_blocked": EventSpec(
            "tasks",
            "delegated_effect",
            "task",
            "deny",
            _DENIED,
            frozenset(
                {"grant_unavailable", "generation_changed", "deadline_exceeded", "output_invalid"}
            ),
            frozenset({"config"}),
            denial=True,
            throttled=True,
        ),
        # Leitura do Assistente ou criação vinculada recusada. Global: o projeto
        # pedido vem do cliente e não é registrado; o alvo é a superfície fixa.
        "assistant.project_denied": EventSpec(
            "assistant",
            "project_access",
            "global",
            "deny",
            _DENIED,
            frozenset({"read_refused", "bind_refused"}),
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
        # Emissor: kairos_web/auth_events.py (middleware, login, WebSockets,
        # Assistente e criação de sessão de projeto). Alvo é o template da rota.
        "auth.denied": EventSpec(
            "web",
            "authentication",
            "global",
            "deny",
            _DENIED,
            frozenset(
                {
                    "session_token_missing",
                    "session_token_invalid",
                    "login_code_invalid",
                    "login_token_invalid",
                    "browser_session_required",
                    "websocket_credential_missing",
                    "websocket_credential_invalid",
                    "origin_mismatch",
                    "csrf_mismatch",
                    "share_token_unknown",
                }
            ),
            frozenset({"config"}),
            denial=True,
            budget="web_auth",
            rate_by_reason=True,
        ),
        # Emissor pendente: coleta de auditoria (kairos_security/service.py).
        "audit.collection_failed": EventSpec(
            "security",
            "audit_collection",
            "task",
            "not_applicable",
            frozenset({"failed"}),
            frozenset(
                {
                    "detector_failed",
                    "coverage_lost",
                    "target_unavailable",
                    "collection_stalled",
                    "state_invalid",
                }
            ),
            _BOTH,
        ),
        # Emissor: monitor de auditoria do cron (kairos_cron/scheduler.py, E1.7).
        # Achado novo, agravado ou reincidente; a contagem vai em ``count``.
        "audit.findings_changed": EventSpec(
            "security",
            "audit_findings",
            "task",
            "not_applicable",
            frozenset({"changed"}),
            frozenset({"new_finding", "aggravated_finding", "recurring_finding"}),
            _BOTH,
        ),
        # Emissor: ativação, pausa e remoção do monitor de auditoria do cron.
        "audit.monitor_changed": EventSpec(
            "security",
            "audit_monitor",
            "task",
            "not_applicable",
            frozenset({"changed"}),
            frozenset({"activated", "paused", "removed"}),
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
        "security_journal.suppressed": EventSpec(
            "security_journal",
            "suppression_summary",
            "global",
            "not_applicable",
            frozenset({"suppressed"}),
            frozenset({"rate_limited", "anonymous_budget"}),
            budget="summary",
        ),
        "security_journal.degradation_reset": EventSpec(
            "security_journal",
            "degradation_reset",
            "global",
            "not_applicable",
            frozenset({"reset"}),
            frozenset({"operator_reset"}),
            timeline=True,
        ),
        # Kill switch das tarefas: pausa e retomada das admissões, com motivo
        # de um vocabulário fechado. Global: vale para todos os projetos.
        "task.admission_control": EventSpec(
            "tasks",
            "admission_control",
            "global",
            "not_applicable",
            frozenset({"paused", "resumed", "cancel_failed"}),
            frozenset({"operator_request", "incident", "maintenance", "cancel_delivery_failed"}),
            frozenset({"config"}),
            timeline=True,
        ),
        "retention.config_invalid": EventSpec(
            "security_journal",
            "retention_config",
            "global",
            "not_applicable",
            frozenset({"defaulted"}),
            frozenset({"invalid_retention_config"}),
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
            budget="retention",
        ),
        "retention.discarded": EventSpec(
            "security_journal",
            "retention",
            "global",
            "not_applicable",
            frozenset({"discarded"}),
            frozenset({"age", "storage_pressure"}),
            budget="retention",
        ),
        "retention.hold_placed": EventSpec(
            "security_journal",
            "incident_hold",
            "global",
            "not_applicable",
            frozenset({"placed"}),
            frozenset({"incident"}),
            timeline=True,
            budget="retention",
        ),
        "retention.hold_released": EventSpec(
            "security_journal",
            "incident_hold",
            "global",
            "not_applicable",
            frozenset({"released"}),
            frozenset({"incident"}),
            timeline=True,
            budget="retention",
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


def _is_identifier(value: object, pattern: re.Pattern[str]) -> bool:
    # Identificadores são validados pelo formato: ids legítimos (``call_``+token,
    # ``protected_``+token) têm forma de token. Recusa prefixo de credencial em
    # qualquer posição, mas não aplica a heurística de entropia, que vale para
    # texto e recusaria ids legítimos.
    return (
        isinstance(value, str)
        and bool(pattern.fullmatch(value))
        and _SECRET_PREFIX.search(value) is None
    )


def _ident(value: object, pattern: re.Pattern[str], what: str) -> str:
    if not _is_identifier(value, pattern):
        raise ValueError(f"{what} inválido")
    return value  # type: ignore[return-value]


def _optional_ident(value: object, pattern: re.Pattern[str], what: str) -> str | None:
    return None if value is None else _ident(value, pattern, what)


# -- contexto de correlação -------------------------------------------------


def tool_call_ref(call_id: str) -> str:
    """IDs fora do contrato do diário recebem uma referência opaca por chamada."""
    if _is_identifier(call_id, _SESSION) and re.fullmatch(
        r"(?:call[_-]|toolu_|fc_)[A-Za-z0-9_-]+", call_id
    ):
        return call_id
    return "opaque-" + uuid.uuid4().hex


def valid_project_id(value: object) -> bool:
    """Identificador de projeto aceito pelo catálogo (sem prosa, caminho ou segredo)."""
    return _is_identifier(value, _PROJECT)


def project_ref(label: str) -> str:
    """Identificador de projeto a partir de um rótulo exibível.

    Rótulos com espaços ou acentos poderiam carregar prosa; viram um digest
    estável. Rótulos que já são identificadores seguros ficam como estão.
    """
    if not isinstance(label, str) or not label:
        raise ValueError("rótulo de projeto inválido")
    if _is_identifier(label, _PROJECT):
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
    # Chave interna da cota de recusas por tipo e motivo. Não vai ao diário.
    denial_scope: str | None = None

    def __post_init__(self) -> None:
        if not isinstance(self.home, Path):
            raise ValueError("home inválido")
        _ident(self.session_id, _SESSION, "session_id")
        _ident(self.project_id, _PROJECT, "project_id")
        _optional_ident(self.task_id, _SESSION, "task_id")
        _optional_ident(self.parent_task_id, _SESSION, "parent_task_id")
        _optional_ident(self.denial_scope, _SESSION, "denial_scope")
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


def _settle(outcome: EmitOutcome, home: Path | None = None) -> EmitOutcome:
    with _degradation.lock:
        _degradation.counts[outcome.status] += 1
        if not outcome.ok:
            _degradation.last_failure = outcome.status
            _degradation.last_failure_at = _timestamp(datetime.now(UTC))
    # Supressões são persistidas pelo resumo agregado; as demais falhas, aqui.
    if home is not None and outcome.status not in ("written", "suppressed"):
        _persist_degradation(home, outcome.status, 1)
    return outcome


def _persist_degradation(home: Path, status: str, amount: int) -> None:
    from kairos_observability.security_journal import record_degradation

    try:
        record_degradation(home, status, amount=amount)
    except Exception:  # noqa: BLE001
        # DELIBERADO: o diário pode ser exatamente o que falhou; a contagem em
        # memória (``degradation_snapshot``) continua registrando o evento.
        return


def reset_degradation(home: Path) -> dict[str, Any]:
    """Zera a degradação acumulada no disco e registra o reset como evento.

    Devolve o acumulado anterior. O contador em memória do processo não muda.
    """
    from kairos_observability.security_journal import reset_degradation as reset_on_disk

    previous = reset_on_disk(home)
    outcome = emit_security_event(
        "security_journal.degradation_reset",
        result="reset",
        reason="operator_reset",
        target_ref="degradation",
        home=home,
    )
    return {"previous": previous, "event": outcome.status}


def degradation_snapshot() -> dict[str, Any]:
    """Contagem de emissões por resultado neste processo; não-``written`` é degradação.

    O estado acumulado entre processos fica no disco: ver
    ``security_journal.read_degradation`` e ``kairos security-events status``.
    """
    with _degradation.lock:
        snapshot: dict[str, Any] = dict(_degradation.counts)
        snapshot["last_failure"] = _degradation.last_failure
        snapshot["last_failure_at"] = _degradation.last_failure_at
        snapshot["degraded"] = _degradation.last_failure is not None
    return snapshot


# -- negações anônimas: cota, orçamento e resumo -------------------------------------

#: Negações globais vêm de tráfego não autenticado (cookie inválido, assinatura
#: de webhook). Duas barreiras: cota por tipo/motivo/alvo por minuto e
#: orçamento de bytes (``ANONYMOUS_SHARE`` do teto) no armazenamento. O
#: excedente vira ``suppressed`` e é agregado em ``security_journal.suppressed``
#: com contagem, no máximo um resumo por tipo/causa por período.
GLOBAL_DENIALS_PER_MINUTE = 60
SUMMARY_PERIOD = timedelta(minutes=1)
SUMMARY_COALESCE = timedelta(hours=1)
_RATE_WINDOW = timedelta(minutes=1)
_admission_lock = threading.Lock()
_admission: dict[tuple[str, str, str, str], list[datetime]] = {}
_pending: dict[tuple[str, str, str], int] = {}
_last_summary: dict[str, datetime] = {}
_last_key_summary: dict[tuple[str, str, str], datetime] = {}
_config_reported: set[str] = set()


def _within(earlier: datetime, later: datetime, span: timedelta) -> bool:
    return timedelta(0) <= later - earlier < span


def _admit_global(home: Path, code: str, reason: object, target: object, now: datetime) -> bool:
    key = (str(home), code, str(reason)[:64], str(target)[:96])
    with _admission_lock:
        if len(_admission) > 4096:
            _admission.clear()
        recent = [
            moment for moment in _admission.get(key, ()) if _within(moment, now, _RATE_WINDOW)
        ]
        if len(recent) >= GLOBAL_DENIALS_PER_MINUTE:
            _admission[key] = recent
            return False
        recent.append(now)
        _admission[key] = recent
        return True


def _suppress(home: Path, code: str, cause: str) -> None:
    with _admission_lock:
        key = (str(home), code, cause)
        _pending[key] = _pending.get(key, 0) + 1


def flush_suppressed(
    home: Path,
    *,
    clock: Callable[[], datetime] | None = None,
    policy: Any = None,
    force: bool = True,
) -> int:
    """Grava os resumos pendentes de supressão deste diário; devolve quantos gravou.

    Sem ``force``, cada tipo/causa tem no máximo um resumo por
    ``SUMMARY_COALESCE``: sob inundação contínua a contagem acumula e sai de
    hora em hora. Contagens que não puderam ser gravadas continuam pendentes
    (e se perdem se o processo terminar sem conseguir gravá-las).
    """
    moment = (clock or (lambda: datetime.now(UTC)))()
    root = str(home)
    with _admission_lock:
        last = _last_summary.get(root)
        if not force and last is not None and _within(last, moment, SUMMARY_PERIOD):
            return 0
        _last_summary[root] = moment
        batch = {
            key: count
            for key, count in _pending.items()
            if key[0] == root
            and count
            and (
                force
                or key not in _last_key_summary
                or not _within(_last_key_summary[key], moment, SUMMARY_COALESCE)
            )
        }
        for key in batch:
            _pending.pop(key, None)
    written = 0
    for key, count in sorted(batch.items()):
        _, code, cause = key
        outcome = emit_security_event(
            "security_journal.suppressed",
            result="suppressed",
            reason=cause,
            target_ref=f"code:{code}",
            home=Path(home),
            clock=lambda: moment,
            policy=policy,
            count=count,
        )
        with _admission_lock:
            if outcome.ok:
                _last_key_summary[key] = moment
            else:
                _pending[key] = _pending.get(key, 0) + count
        if outcome.ok:
            written += 1
            _persist_degradation(Path(home), "suppressed", count)
    return written


def _flush_at_exit() -> None:
    """Última tentativa de gravar resumos pendentes ao encerrar o processo."""
    with _admission_lock:
        homes = {key[0] for key, count in _pending.items() if count}
    for root in homes:
        # Não recria diretórios que já sumiram (ex.: diretórios temporários).
        if (Path(root) / "logs" / "security").is_dir():
            try:
                flush_suppressed(Path(root))
            except Exception:  # noqa: BLE001, S112
                # DELIBERADO: encerramento não pode falhar por causa do diário.
                continue


atexit.register(_flush_at_exit)


# -- emissão -------------------------------------------------------------------


def _timestamp(moment: datetime) -> str:
    if moment.tzinfo is None or moment.utcoffset() is None:
        raise ValueError("horário sem fuso")
    return moment.astimezone(UTC).isoformat(timespec="microseconds").replace("+00:00", "Z")


def _tool_reference(
    home: Path, name: object, arguments: object, declared: frozenset[str] | None
) -> dict[str, Any]:
    from kairos_observability.security_journal import reference_digest

    tool = _token(name, _TOOL, "tool_name")
    if arguments is None:
        arguments = {}
    if not isinstance(arguments, dict):
        raise ValueError("tool_arguments inválido")
    # Só nomes declarados no schema da ferramenta são registrados; nomes que o
    # modelo inventou entram apenas na contagem.
    names = declared or frozenset()
    keys = sorted(
        key
        for key in arguments
        if isinstance(key, str) and key in names and _ARG_KEY.fullmatch(key)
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


def _applied_policy(home: Path, policy: Any, clock: Callable[[], datetime] | None) -> Any:
    """Política aplicada; configuração inválida cai nos padrões e é registrada uma vez."""
    from kairos_observability.security_journal import RetentionPolicy, load_retention_policy

    if policy is not None:
        return policy
    try:
        return load_retention_policy(home)
    except ValueError:
        fallback = RetentionPolicy()
        root = str(home)
        with _admission_lock:
            first = root not in _config_reported
            _config_reported.add(root)
        if first:
            emit_security_event(
                "retention.config_invalid",
                result="defaulted",
                reason="invalid_retention_config",
                target_ref="config:security_events",
                home=Path(home),
                clock=clock,
                policy=fallback,
            )
        return fallback


def _rate_scope(spec: EventSpec, target_ref: object, bound, denial_scope) -> str:
    """Chave da cota por minuto (além do tipo e do motivo)."""
    if spec.rate_by_reason:
        return "*"
    if denial_scope:
        return denial_scope
    if spec.correlation == "global":
        return str(target_ref)
    return f"{target_ref}|{bound.session_id}"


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
    tool_argument_names: frozenset[str] | None = None,
    revisions: Mapping[str, str] | None = None,
    clock: Callable[[], datetime] | None = None,
    policy: Any = None,
    count: int = 1,
) -> EmitOutcome:
    """Valida e grava um evento. **Nunca levanta**: o resultado é explícito.

    ``tool_call_id`` é opcional: sem ele o evento de ferramenta é gravado com o
    campo nulo (chamador não correlacionou a chamada), não recusado.
    """
    from kairos_observability.security_journal import (
        AnonymousBudgetExhausted,
        StorageFull,
        append_line,
    )

    target_home: Path | None = None
    try:
        spec = CATALOG.get(code) if isinstance(code, str) else None
        if spec is None:
            return _settle(EmitOutcome("rejected", detail="unknown_code"))
        bound = context if context is not None else _current.get()
        if spec.correlation != "global" and bound is None:
            unbound_home = Path(home) if home is not None else default_home()
            return _settle(EmitOutcome("unbound", detail="missing_correlation"), unbound_home)
        if spec.correlation != "global":
            target_home = bound.home
        elif home is not None:
            target_home = Path(home)
        else:
            target_home = bound.home if bound is not None else default_home()
        now = (clock or (lambda: datetime.now(UTC)))()
        denial_scope = bound.denial_scope if spec.denial and spec.correlation == "task" else None
        if spec.pool in ("anonymous", "web_auth") or spec.throttled or denial_scope is not None:
            flush_suppressed(target_home, clock=lambda: now, policy=policy, force=False)
            scope = _rate_scope(spec, target_ref, bound, denial_scope)
            if not _admit_global(target_home, code, reason, scope, now):
                _suppress(target_home, code, "rate_limited")
                return _settle(EmitOutcome("suppressed", detail="rate_limited"))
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
                moment=now,
                tool_call_id=tool_call_id,
                tool_name=tool_name,
                tool_arguments=tool_arguments,
                tool_argument_names=tool_argument_names,
                count=count,
            )
        except (ValueError, TypeError) as exc:
            return _settle(EmitOutcome("rejected", detail=_detail(exc)), target_home)
        line = (json.dumps(record, separators=(",", ":"), ensure_ascii=False) + "\n").encode()
        try:
            applied = _applied_policy(target_home, policy, clock)
            day = now.astimezone(UTC).date()
            append_line(target_home, day, line, policy=applied, pool=spec.pool)
        except AnonymousBudgetExhausted:
            if spec.pool == "summary":
                # O próprio resumo não cabe: a contagem fica pendente no chamador.
                return _settle(EmitOutcome("storage_full", detail="summary_budget"))
            _suppress(target_home, code, "anonymous_budget")
            return _settle(EmitOutcome("suppressed", detail="anonymous_budget"))
        except StorageFull:
            return _settle(EmitOutcome("storage_full", detail="ceiling_reached"), target_home)
        return _settle(EmitOutcome("written", event_id=record["event_id"]))
    except Exception:  # noqa: BLE001
        # DELIBERADO: o contrato é nunca levantar para o ponto de negação. A
        # falha não é engolida: vira ``failed``, contado em memória e no disco.
        return _settle(EmitOutcome("failed", detail="write_failed"), target_home)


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
    moment: datetime,
    tool_call_id: object,
    tool_name: object,
    tool_arguments: object,
    tool_argument_names: frozenset[str] | None,
    count: object,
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
    record: dict[str, Any] = {
        "schema_version": SCHEMA_VERSION,
        "event_id": uuid.uuid4().hex,
        "timestamp": _timestamp(moment),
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
        "count": count,
        "policy_revision": _revision_value("policy", spec, explicit, bound, home),
        "config_revision": _revision_value("config", spec, explicit, bound, home),
    }
    if spec.tool:
        record["tool_call_id"] = _optional_ident(tool_call_id, _SESSION, "tool_call_id")
        record["tool_ref"] = _tool_reference(home, tool_name, tool_arguments, tool_argument_names)
    elif any(
        value is not None
        for value in (tool_call_id, tool_name, tool_arguments, tool_argument_names)
    ):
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
        "count",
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
    if type(record["count"]) is not int or not 1 <= record["count"] <= 1_000_000_000:
        raise ValueError("count inválido")
    _validate_correlation(spec, record)
    _validate_revisions(spec, record)
    if spec.tool:
        _optional_ident(record["tool_call_id"], _SESSION, "tool_call_id")
        _validate_tool_ref(record["tool_ref"])


def _validate_correlation(spec: EventSpec, record: Mapping[str, Any]) -> None:
    if spec.correlation == "global":
        names = ("session_id", "project_id", "task_id", "parent_task_id")
        if any(record[name] is not None for name in names):
            raise ValueError("evento global com correlação")
        return
    _ident(record["session_id"], _SESSION, "session_id")
    _ident(record["project_id"], _PROJECT, "project_id")
    if spec.correlation == "task":
        _ident(record["task_id"], _SESSION, "task_id")
    else:
        _optional_ident(record["task_id"], _SESSION, "task_id")
    _optional_ident(record["parent_task_id"], _SESSION, "parent_task_id")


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


class LoadedEvents(NamedTuple):
    state: str
    events: list[dict[str, Any]]
    error: str | None
    skipped_lines: int = 0


CORRUPTION_LIMITATION = "Linhas inválidas do diário foram isoladas; os eventos delas não aparecem."


def _parse_line(line: bytes, day: date, seen: set[str]) -> dict[str, Any]:
    from kairos_observability.security_journal import MAX_LINE_BYTES

    if len(line) > MAX_LINE_BYTES or not line.endswith(b"\n"):
        raise ValueError("linha inválida")
    record = json.loads(line.decode("utf-8"), object_pairs_hook=_unique)
    _validate(record)
    if datetime.fromisoformat(record["timestamp"]).date() != day:
        raise ValueError("evento fora do segmento do dia")
    if record["event_id"] in seen:
        raise ValueError("event_id repetido")
    seen.add(record["event_id"])
    return record


def load_security_events(home: Path, *, tolerate_corruption: bool = False) -> LoadedEvents:
    """Todos os eventos válidos, do mais antigo ao mais novo; somente leitura.

    Estados: ``ready``, ``unavailable`` (nunca criado) ou ``error``. No modo
    estrito (padrão), um registro inválido, de versão desconhecida ou com
    ``event_id`` repetido invalida a leitura inteira — investigação sobre
    diário adulterado não é confiável. ``tolerate_corruption`` isola as linhas
    inválidas e devolve quantas foram puladas, para o leitor declarar a
    limitação.
    """
    from kairos_observability.security_journal import read_segments

    try:
        segments = read_segments(Path(home))
    except FileNotFoundError:
        return LoadedEvents("unavailable", [], None)
    except (ValueError, TypeError):
        return LoadedEvents("error", [], "invalid_journal")
    except OSError:
        return LoadedEvents("error", [], "read_failed")
    events: list[dict[str, Any]] = []
    seen: set[str] = set()
    skipped = 0
    for day, body in segments:
        for line in body.splitlines(keepends=True):
            try:
                events.append(_parse_line(line, day, seen))
            except (ValueError, TypeError, KeyError, RecursionError, UnicodeDecodeError):
                if not tolerate_corruption:
                    return LoadedEvents("error", [], "invalid_journal")
                skipped += 1
    events.sort(key=lambda event: event["timestamp"])
    return LoadedEvents("ready", events, None, skipped)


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
    tolerate_corruption: bool = False,
) -> dict[str, Any]:
    """Eventos mais recentes primeiro, filtrados; não cria arquivos.

    Com ``tolerate_corruption``, a resposta traz ``skipped_lines`` e
    ``limitations`` (ver ``load_security_events``).
    """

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
            _ident(project_id, _PROJECT, "project_id")
        lower, upper = _moment(since), _moment(until)
        if codes is not None and not set(codes) <= set(CATALOG):
            raise ValueError
    except (ValueError, TypeError):
        return response("error", error="invalid_filters")
    loaded = load_security_events(home, tolerate_corruption=tolerate_corruption)
    if loaded.state != "ready":
        return response(loaded.state, error=loaded.error)
    events = loaded.events
    matching = [
        event
        for event in reversed(events)
        if (project_id is None or event["project_id"] == project_id)
        and (lower is None or event["timestamp"] >= lower)
        and (upper is None or event["timestamp"] <= upper)
        and (codes is None or event["code"] in codes)
    ]
    payload = response("ready", matching[:limit])
    if tolerate_corruption:
        payload["skipped_lines"] = loaded.skipped_lines
        payload["limitations"] = [CORRUPTION_LIMITATION] if loaded.skipped_lines else []
    return payload
