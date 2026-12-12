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
