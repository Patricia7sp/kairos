"""Identidade e concessão de uma tarefa vinculada a um turno do runtime."""

import hashlib
import json
from dataclasses import dataclass, field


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


@dataclass(frozen=True, slots=True)
class RuntimeTask:
    id: str
    turn_id: str
    parent_id: str | None
    depends_on: tuple[str, ...]
