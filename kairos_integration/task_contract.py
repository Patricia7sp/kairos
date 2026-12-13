"""Identidade e concessão de tarefas ligadas a um turno do runtime ou a uma coleta."""

from __future__ import annotations

import hashlib
import json
from collections.abc import Mapping
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    from kairos_integration.task_scope import TaskScope


@dataclass(frozen=True, slots=True)
class RuntimeTaskRequest:
    principal: str
    project: str
    revision: str
    session_id: str
    idempotency_key: str
    content: str = field(repr=False)
    parent_id: str | None = None
    depends_on: tuple[str, ...] = ()

    def digest(self) -> str:
        payload = [
            self.revision,
            self.session_id,
            self.content,
            self.parent_id,
            sorted(self.depends_on),
        ]
        return hashlib.sha256(json.dumps(payload, ensure_ascii=False).encode()).hexdigest()


@dataclass(frozen=True, slots=True)
class RuntimeTaskGrant:
    ref: str = field(repr=False)
    generation: str
    deadline: float
    can_delegate: bool
    #: Escopo efetivo resolvido pelo servidor; sem ele a tarefa não delega.
    scope: TaskScope | None = None


@dataclass(frozen=True, slots=True)
class RuntimeTask:
    id: str
    turn_id: str
    parent_id: str | None
    depends_on: tuple[str, ...]


#: Referências que um filho de coleta pode receber. Memória não tem vínculo de
#: projeto nem revisão, e credencial nunca é contexto de filho.
REFERENCE_KINDS = frozenset({"task", "audit_run"})
OBJECTIVE_LIMIT = 4000
#: Tetos por pedido: o contexto do filho é mínimo e cada item custa uma
#: consulta na transação de admissão.
MAX_REFERENCES = 16
MAX_DEPENDENCIES = 16


@dataclass(frozen=True, slots=True)
class TaskReference:
    kind: str
    id: str


@dataclass(frozen=True, slots=True)
class AuditTaskRequest:
    """Pedido de coleta delegada. O texto só propõe o objetivo; o servidor resolve o resto."""

    principal: str
    project: str
    revision: str
    parent_id: str
    idempotency_key: str
    objective: str = field(repr=False)
    depends_on: tuple[str, ...] = ()
    references: tuple[TaskReference, ...] = ()
    tools: tuple[str, ...] | None = None
    destinations: tuple[str, ...] | None = None
    limits: tuple[tuple[str, float], ...] = ()

    def digest(self) -> str:
        payload = [
            "audit",
            self.revision,
            self.parent_id,
            self.objective,
            sorted(self.depends_on),
            sorted([reference.kind, reference.id] for reference in self.references),
            None if self.tools is None else sorted(self.tools),
            None if self.destinations is None else sorted(self.destinations),
            sorted(self.limits),
        ]
        return hashlib.sha256(json.dumps(payload, ensure_ascii=False).encode()).hexdigest()


@dataclass(frozen=True, slots=True)
class AuditTask:
    id: str
    audit_run_id: str
    parent_id: str
    depends_on: tuple[str, ...]
    deadline: float
    generation: str
    scope_digest: str
    scope: TaskScope = field(repr=False, compare=False)


@dataclass(frozen=True, slots=True)
class ChildContext:
    """Tudo o que o filho recebe: objetivo, contrato e referências verificadas.

    O objetivo é dado proposto pelo modelo, não instrução de administração: ele
    não muda perfil, destino, limites nem concessão, todos resolvidos no servidor.
    """

    task_id: str
    objective: str = field(repr=False)
    contract: str = "snapshot_static/audit_result_v1"
    references: tuple[TaskReference, ...] = ()


@dataclass(frozen=True, slots=True)
class ChildResult:
    """Saída do filho entregue ao pai como dado não confiável, já validada."""

    task_id: str
    audit_run_id: str
    project: str
    revision: str
    execution_state: str
    policy_outcome: str
    data: Mapping[str, Any] = field(repr=False)
    trusted: bool = False


@dataclass(frozen=True, slots=True)
class TaskStatus:
    """Estado público calculado na leitura a partir da fonte canônica."""

    task_id: str
    state: str
    cause: str | None
    execution_state: str
    policy_outcome: str
    #: Uso medido pela fonte; o que o backend não mede fica em ``unknown``.
    usage: Mapping[str, float] = field(default_factory=dict)
    unknown: tuple[str, ...] = ()


def audit_task_state(execution_state, policy_outcome, error_code, coverage_complete):
    """Projeção do desenho: cobertura parcial é inconclusiva; prazo exige motivo da fonte."""
    if execution_state == "running":
        return "running", None
    if execution_state == "interrupted":
        return "interrupted", error_code
    if execution_state == "cancelled":
        return "cancelled", None
    if execution_state == "failed" and error_code in ("deadline_exceeded", "audit_timeout"):
        return "timed_out", error_code
    if execution_state == "completed" and coverage_complete and policy_outcome != "unknown":
        return "succeeded", None
    if execution_state in ("completed", "partial") or (
        execution_state == "failed" and error_code is None
    ):
        return "failed", "audit_inconclusive"
    return "failed", error_code


@dataclass(frozen=True, slots=True)
class TreeStatus:
    """Árvore pai/filhos. ``cancelled`` só com todos os membros inativos."""

    task_id: str
    state: str
    cause: str | None
    cancel_requested: bool
    members: Mapping[str, str] = field(default_factory=dict)


#: Estado do turno do runtime projetado como estado público de um membro.
RUNTIME_TERMINAL = {
    "completed": "succeeded",
    "failed": "failed",
    "cancelled": "cancelled",
    "interrupted": "interrupted",
}


#: Motivos aceitos para pausar ou retomar as admissões de tarefas.
ADMISSION_CONTROL_REASONS = frozenset({"operator_request", "incident", "maintenance"})


@dataclass(frozen=True, slots=True)
class AdmissionControl:
    paused: bool
    changed_by: str | None
    changed_at: float | None
    reason: str | None
    #: Raízes cujo cancelamento falhou na última pausa; as demais seguiram.
    failures: tuple[str, ...] = ()


#: Vereditos da conclusão de segurança do pai (AG-05). Nenhum é "seguro":
#: ``no_blocking_findings`` só diz que a política não bloqueou com cobertura
#: integral; ``inconclusive`` é visível e nunca vira resumo tranquilizador.
SECURITY_VERDICTS = frozenset(
    {"pending", "inconclusive", "blocking_findings", "no_blocking_findings"}
)


@dataclass(frozen=True, slots=True)
class SecurityConclusion:
    """Conclusão do pai sobre os filhos de coleta, a partir das fontes validadas."""

    task_id: str
    verdict: str
    #: ``(tarefa, código)`` de cada filho que impede a conclusão.
    causes: tuple[tuple[str, str], ...] = ()
    #: ``(tarefa, coleta)`` dos resultados entregues e usados na conclusão.
    references: tuple[tuple[str, str], ...] = ()
