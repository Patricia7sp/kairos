"""Contratos agnósticos de transporte para a rota de interação.

Este módulo é a fronteira entre as superfícies (Web, terminal e futuros
canais) e a execução de um turno.  Os tipos não conhecem FastAPI, CLI ou uma
implementação concreta de provider.
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass, field
from enum import StrEnum
from types import MappingProxyType
from typing import Any

from kairos_providers.adapter_contract import (
    CanonicalToolCall,
    ProviderError,
    ProviderEvent,
)
from kairos_providers.base import TokenUsage
from kairos_providers.contracts import ProviderModelRef, SelectionReason
from kairos_skills.runtime import SkillSnapshot, validate_skill_snapshots

__all__ = [
    "InteractionCost",
    "InteractionEnvelope",
    "InteractionEvent",
    "InteractionEventKind",
    "InteractionPersistenceError",
    "InteractionResult",
    "InteractionSelectionSnapshot",
    "InteractionServiceError",
    "InteractionServiceUnavailableError",
    "InteractionToolResult",
]


class InteractionEventKind(StrEnum):
    """Eventos canônicos emitidos durante um turno."""

    TURN_START = "turn_start"
    SKILL_CATALOG_READY = "skill_catalog_ready"
    SKILL_CATALOG_SKIPPED = "skill_catalog_skipped"
    DELTA = "delta"
    REASONING_DELTA = "reasoning_delta"
    TOOL_CALL = "tool_call"
    TOOL_RESULT = "tool_result"
    TOOL_APPROVAL_REQUEST = "tool_approval_request"
    USAGE = "usage"
    TURN_ERROR = "turn_error"
    TURN_END = "turn_end"


class InteractionServiceError(Exception):
    """Safe service failure that transports can serialize without internals."""

    def __init__(self, error_kind: str, message: str, *, retryable: bool) -> None:
        self.error_kind = error_kind
        self.message = message
        self.retryable = retryable
        super().__init__(message)


class InteractionPersistenceError(InteractionServiceError):
    """The final accounting batch could not be made durable."""

    def __init__(self) -> None:
        super().__init__(
            "persistence",
            "não foi possível persistir a contabilidade do turno",
            retryable=True,
        )


class InteractionServiceUnavailableError(InteractionServiceError):
    """The composed service stopped accepting new interaction turns."""

    def __init__(self) -> None:
        super().__init__(
            "unavailable",
            "serviço de interação indisponível",
            retryable=True,
        )


def _freeze(value: Any) -> Any:
    """Recursively freeze JSON-like values used in turn parameters."""

    if isinstance(value, Mapping):
        return MappingProxyType({key: _freeze(item) for key, item in value.items()})
    if isinstance(value, (list, tuple)):
        return tuple(_freeze(item) for item in value)
    if isinstance(value, (set, frozenset)):
        return frozenset(_freeze(item) for item in value)
    return value


def _immutable_parameters(parameters: Mapping[str, Any]) -> Mapping[str, Any]:
    """Take a recursively immutable copy of caller-owned parameters."""

    if not isinstance(parameters, Mapping):
        raise TypeError("parameters deve ser um mapping")
    return _freeze(parameters)


@dataclass(frozen=True)
class InteractionEnvelope:
    """A normalized user turn, independent of its transport."""

    conversation_id: str
    source: str
    content: str
    profile: str | None = None
    activity: str | None = None
    override: ProviderModelRef | None = None
    parameters: Mapping[str, Any] = field(default_factory=dict)
    idempotency_key: str | None = None
    web_search: bool = False
    tools: bool = False
    workspace: str | None = None
    skills: tuple[SkillSnapshot, ...] = ()
    skills_catalog: bool = False
    skills_catalog_auto: bool = False
    learn_request: str | None = None
    #: Fuso IANA de quem conversa; o servidor costuma rodar em UTC.
    time_zone: str | None = None

    def _validate_learn_intent(self) -> None:
        if self.learn_request is not None:
            if self.source != "cli":
                raise ValueError("/learn só está disponível no Chat da CLI.")
            if not isinstance(self.learn_request, str) or not self.learn_request.strip():
                raise ValueError("/learn exige um pedido não vazio.")
            if self.skills:
                raise ValueError("/learn não aceita seleção explícita de skills.")

    def __post_init__(self) -> None:
        self._validate_learn_intent()
        self._validate_catalog_intent()
        if self.workspace is not None:
            from pathlib import Path

            if not isinstance(self.workspace, str) or not Path(self.workspace).is_absolute():
                raise ValueError("workspace deve ser um diretório absoluto")
        if type(self.web_search) is not bool:
            raise TypeError("web_search deve ser booleano")
        if type(self.tools) is not bool:
            raise TypeError("tools deve ser booleano")
        if not isinstance(self.conversation_id, str) or not self.conversation_id.strip():
            raise ValueError("conversation_id é obrigatório")
        if not isinstance(self.source, str) or not self.source.strip():
            raise ValueError("source é obrigatório")
        if not isinstance(self.content, str) or not self.content.strip():
            raise ValueError("content é obrigatório")
        if self.profile is not None and not isinstance(self.profile, str):
            raise TypeError("profile deve ser uma string ou None")
        if self.activity is not None and not isinstance(self.activity, str):
            raise TypeError("activity deve ser uma string ou None")
        if self.idempotency_key is not None and not isinstance(self.idempotency_key, str):
            raise TypeError("idempotency_key deve ser uma string ou None")
        if self.time_zone is not None and not isinstance(self.time_zone, str):
            raise TypeError("time_zone deve ser uma string ou None")
        object.__setattr__(self, "parameters", _immutable_parameters(self.parameters))
        object.__setattr__(self, "skills", validate_skill_snapshots(self.skills))

    def _validate_catalog_intent(self) -> None:
        if type(self.skills_catalog) is not bool:
            raise TypeError("skills_catalog deve ser booleano")
        if type(self.skills_catalog_auto) is not bool:
            raise TypeError("skills_catalog_auto deve ser booleano")
        if self.skills_catalog and self.skills_catalog_auto:
            raise ValueError("Exigência explícita e catálogo automático são mutuamente exclusivos.")
        if (self.skills_catalog or self.skills_catalog_auto) and self.source not in {"cli", "web"}:
            raise ValueError("Catálogo de skills só está disponível no Chat da CLI e da Web.")


@dataclass(frozen=True)
class InteractionSelectionSnapshot:
    """The effective provider selection captured for one turn."""

    ref: ProviderModelRef
    reason: SelectionReason
    parameters: Mapping[str, Any] = field(default_factory=dict)
    credential_id: str | None = None

    def __post_init__(self) -> None:
        object.__setattr__(self, "parameters", _immutable_parameters(self.parameters))


@dataclass(frozen=True)
class InteractionCost:
    """Cost accounting known at the end of a turn, never secret material."""

    estimated_usd: float | None = None
    actual_usd: float | None = None
    status: str = "unknown"
    source: str | None = None


@dataclass(frozen=True)
class InteractionResult:
    """Immutable accumulated result of a completed or partial turn."""

    text: str = ""
    reasoning: str = ""
    tool_calls: tuple[CanonicalToolCall, ...] = ()
    usage: TokenUsage | None = None
    finish_reason: str | None = None
    error: str | None = None
    retryable: bool = False


@dataclass(frozen=True)
class InteractionToolResult:
    """Safe, transport-neutral representation of a tool result."""

    tool_call_id: str
    content: str
    is_error: bool = False

    def __post_init__(self) -> None:
        if not isinstance(self.tool_call_id, str) or not self.tool_call_id.strip():
            raise ValueError("tool_call_id é obrigatório")
        if not isinstance(self.content, str):
            raise TypeError("content do resultado deve ser uma string")
        if not isinstance(self.is_error, bool):
            raise TypeError("is_error deve ser booleano")


@dataclass(frozen=True)
class SkillCatalogNotice:
    digest: str
    entries: int
    omitted_skills: int
    omitted_references: int


@dataclass(frozen=True)
class InteractionEvent:
    """A version-neutral event suitable for WebSocket and CLI translators."""

    kind: InteractionEventKind
    conversation_id: str | None = None
    snapshot: InteractionSelectionSnapshot | None = None
    text: str = ""
    reasoning: str = ""
    tool_call: CanonicalToolCall | None = None
    tool_result: InteractionToolResult | None = None
    tool_approval_id: str | None = None
    usage: TokenUsage | None = None
    cost: InteractionCost = field(default_factory=InteractionCost)
    finish_reason: str | None = None
    error: str | None = None
    error_kind: str | None = None
    retryable: bool = False
    catalog_notice: SkillCatalogNotice | None = None
    catalog_skip_reason: str | None = None
    approval_summary: dict[str, object] | None = None

    def __post_init__(self) -> None:
        if not isinstance(self.kind, InteractionEventKind):
            try:
                object.__setattr__(self, "kind", InteractionEventKind(self.kind))
            except ValueError as exc:
                raise ValueError(f"evento de interação desconhecido: {self.kind!r}") from exc
        if self.kind is InteractionEventKind.SKILL_CATALOG_SKIPPED:
            if type(self.catalog_skip_reason) is not str or self.catalog_skip_reason not in {
                "empty",
                "model_tools_unavailable",
                "unavailable",
            }:
                raise ValueError("Motivo de catálogo indisponível inválido.")
        elif self.catalog_skip_reason is not None:
            raise ValueError("Motivo de catálogo indisponível exige evento correspondente.")

    @classmethod
    def turn_start(
        cls,
        snapshot: InteractionSelectionSnapshot,
        conversation_id: str | None = None,
    ) -> InteractionEvent:
        return cls(
            kind=InteractionEventKind.TURN_START,
            conversation_id=conversation_id,
            snapshot=snapshot,
        )

    @classmethod
    def from_provider(cls, event: ProviderEvent) -> InteractionEvent | None:
        """Translate one provider event; finish is closed by the service.

        Provider ``finish`` is deliberately not emitted here: the service
        persists its accumulator first and then emits one canonical
        ``turn_end`` event.
        """

        kind = event.kind
        if kind in {"text_delta", "delta"}:
            return cls(kind=InteractionEventKind.DELTA, text=event.text)
        if kind in {"reasoning_delta", "reasoning"}:
            return cls(kind=InteractionEventKind.REASONING_DELTA, reasoning=event.reasoning)
        if kind == "tool_call":
            return cls(kind=InteractionEventKind.TOOL_CALL, tool_call=event.tool_call)
        if kind == "usage":
            return cls(kind=InteractionEventKind.USAGE, usage=event.usage)
        if kind == "finish":
            return None
        return None

    @classmethod
    def from_tool_result(
        cls,
        result: InteractionToolResult,
        conversation_id: str | None = None,
    ) -> InteractionEvent:
        if not isinstance(result, InteractionToolResult):
            raise TypeError("result deve ser InteractionToolResult")
        return cls(
            kind=InteractionEventKind.TOOL_RESULT,
            conversation_id=conversation_id,
            tool_result=result,
        )

    @classmethod
    def tool_approval_request(
        cls,
        approval_id: str,
        call: CanonicalToolCall,
        conversation_id: str | None = None,
    ) -> InteractionEvent:
        if not isinstance(call, CanonicalToolCall):
            raise TypeError("call deve ser CanonicalToolCall")
        return cls(
            kind=InteractionEventKind.TOOL_APPROVAL_REQUEST,
            conversation_id=conversation_id,
            tool_call=call,
            tool_approval_id=approval_id,
        )

    @classmethod
    def turn_error(cls, error: Exception) -> InteractionEvent:
        if isinstance(error, ProviderError):
            return cls(
                kind=InteractionEventKind.TURN_ERROR,
                error=error.message,
                error_kind=error.kind.value,
                retryable=error.retryable,
            )
        if isinstance(error, InteractionServiceError):
            return cls(
                kind=InteractionEventKind.TURN_ERROR,
                error=error.message,
                error_kind=error.error_kind,
                retryable=error.retryable,
            )
        return cls(kind=InteractionEventKind.TURN_ERROR, error="falha ao executar interação")

    @classmethod
    def turn_end(cls, finish_reason: str | None = None) -> InteractionEvent:
        return cls(kind=InteractionEventKind.TURN_END, finish_reason=finish_reason)
