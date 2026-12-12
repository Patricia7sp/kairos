"""Canal interno: proposta de catálogo e execução vinculada, sem registry genérico."""

from __future__ import annotations

import asyncio
import json
import logging
import re
import sqlite3
import time
from collections.abc import Awaitable, Callable, Mapping
from contextlib import asynccontextmanager
from dataclasses import dataclass, replace
from pathlib import Path
from typing import TypeVar

from kairos_integration.chat_tools import _body_arguments
from kairos_integration.protected_channel import CatalogDestination, SocketProtectedWriter
from kairos_providers import ProviderError, ProviderErrorKind, ProviderModelRef, TokenUsage
from kairos_providers._async_cleanup import run_persistent_cleanup
from kairos_state.repositories.chat_approvals import ChatApprovalDenied, protected_chat_session
from kairos_state.writes import is_busy_error
from kairos_tools.protected_chat_create import TEMPLATE, CreateTarget, ProtectedChatCreate

_SAFE_LABEL = re.compile(r"[\w .-]{1,80}")
_SESSION = re.compile(r"protected_[a-f0-9]{32}")
T = TypeVar("T")
logger = logging.getLogger(__name__)


class ProtectedModelUnavailable(RuntimeError):
    """A seleção da conversa protegida não pode atender um turno."""


def record_protected_denial(
    home: Path | None, reason: str, *, session: str | None = None, project: str | None = None
) -> None:
    """Negação do Chat protegido no diário de segurança; nunca levanta.

    Sem sessão vinculada (cookie, transporte, origem, sessão desconhecida) o
    evento é global. Com sessão e projeto conhecidos, é vinculado à sessão.
    """
    from kairos_security.events import (
        SecurityContext,
        config_revision,
        default_home,
        emit_security_event,
        project_ref,
    )

    target = Path(home) if home is not None else default_home()
    if session is None or project is None:
        emit_security_event(
            "protected_chat.ingress_denied",
            result="denied",
            reason=reason,
            target_ref="protected_chat",
            home=target,
        )
        return
    try:
        # A política não se aplica a este tipo; só a configuração é registrada.
        context = SecurityContext(
            home=target,
            session_id=session,
            project_id=project_ref(project),
            policy_revision="unknown",
            config_revision=config_revision(target),
        )
    except ValueError:
        context = None
    emit_security_event(
        "protected_chat.grant_denied",
        result="denied",
        reason=reason,
        target_ref="protected_chat:approval",
        context=context,
    )


def valid_session(session: str) -> bool:
    return (
        isinstance(session, str)
        and protected_chat_session(session)
        and bool(_SESSION.fullmatch(session))
    )


async def protected_io(operation: Callable[..., T], *args: object) -> T:
    """Não liberar o lease enquanto uma operação já iniciada ainda está escrevendo."""
    result: list[T] = []

    async def run():
        result.append(await asyncio.to_thread(operation, *args))

    outcome = await run_persistent_cleanup(run, task_name="kairos-chat-protected-io")
    if outcome.cancellation is not None:
        raise outcome.cancellation
    if outcome.error is not None:
        raise outcome.error
    return result[0]


@dataclass(frozen=True, slots=True)
class ProtectedBinding:
    project: str
    workspace: str
    target: CreateTarget | CatalogDestination
    model: ProviderModelRef

    def __post_init__(self):
        if not all(_SAFE_LABEL.fullmatch(value) for value in (self.project, self.workspace)):
            raise ChatApprovalDenied()

    def summary(self, expires_at: float) -> dict:
        return {
            "version": 1,
            "action": "create_file",
            "project": self.project,
            "workspace": self.workspace,
            "destination": self.target.relative,
            "template": "notes-v1",
            "content": TEMPLATE.decode(),
            "bytes": len(TEMPLATE),
            "encoding": "UTF-8",
            "expires_at": expires_at,
        }

    def tools(self) -> tuple[dict, ...]:
        return (
            {
                "type": "function",
                "function": {
                    "name": "write_file",
                    "description": "Propõe criar um arquivo novo do catálogo, sem substituir.",
                    "parameters": {
                        "type": "object",
                        "properties": {
                            "path": {"type": "string", "enum": [self.target.relative]},
                            "content": {"type": "string", "enum": [TEMPLATE.decode()]},
                        },
                        "required": ["path", "content"],
                        "additionalProperties": False,
                    },
                },
            },
        )


class ProtectedChatFlow:
    """Montado somente por composição confiável; não lê configuração nem payload de autoridade."""

    def __init__(
        self,
        writer: ProtectedChatCreate | SocketProtectedWriter,
        bindings: Mapping[str, ProtectedBinding],
        *,
        select_model: Callable[[], Awaitable[ProviderModelRef]] | None = None,
        security_home: Path | None = None,
    ):
        if not all(valid_session(session) for session in bindings):
            raise ChatApprovalDenied()
        #: Diário de segurança; ``None`` usa ``$KAIROS_HOME``.
        self.security_home = security_home
        self.writer = writer
        self.ledger = writer.ledger
        self._bindings = dict(bindings)
        self._select_model = select_model

    async def binding_for_turn(self, binding: ProtectedBinding) -> ProtectedBinding:
        if self._select_model is None:
            return binding
        return replace(binding, model=await self._select_model())

    async def verify_text_binding(self, session: str, binding: ProtectedBinding) -> None:
        if not isinstance(binding.target, CatalogDestination):
            raise ChatApprovalDenied()
        catalog = await protected_io(self.ledger.catalog, session)
        if (catalog.generation, catalog.destination) != (
            binding.target.generation,
            binding.target.relative,
        ):
            await asyncio.to_thread(
                record_protected_denial,
                self.security_home,
                "catalog_scope_mismatch",
                session=session,
                project=binding.project,
            )
            raise ChatApprovalDenied()

    def binding(self, session: str) -> ProtectedBinding:
        try:
            return self._bindings[session]
        except KeyError:
            record_protected_denial(self.security_home, "unknown_session")
            raise ChatApprovalDenied() from None

    def decide(self, session, request, decision):
        binding = self.binding(session)
        try:
            self.ledger.decide_web(session, request, decision)
        except ChatApprovalDenied:
            record_protected_denial(
                self.security_home, "approval_refused", session=session, project=binding.project
            )
            raise

    def status(self, session, request):
        binding = self.binding(session)
        try:
            return self.ledger.status(session, request)
        except ChatApprovalDenied:
            record_protected_denial(
                self.security_home, "approval_refused", session=session, project=binding.project
            )
            raise

    def connection(self):
        return ProtectedChatConnection(self)


class ProtectedChatConnection:
    def __init__(self, flow: ProtectedChatFlow):
        self.flow = flow
        self.closed = asyncio.Event()
        self._session = None
        self._generation = None
        self._lock = asyncio.Lock()
        self._turn = None

    def bind(self, session: str) -> ProtectedBinding:
        if self.closed.is_set():
            raise ChatApprovalDenied()
        if self._session not in (None, session):
            record_protected_denial(self.flow.security_home, "session_switch")
            raise ChatApprovalDenied()
        binding = self.flow.binding(session)
        self._session = session
        return binding

    async def attach(self, lease):
        async with self._lock:
            if (
                lease is None
                or lease.session != self._session
                or self.closed.is_set()
                or self._turn is not None
            ):
                raise ChatApprovalDenied()

            async def register():
                if self._generation is None:
                    self._generation = await asyncio.to_thread(
                        self.flow.ledger.scope_generation, lease.session
                    )
                self._turn = await asyncio.to_thread(
                    self.flow.ledger.attach, lease, self._generation
                )

            outcome = await run_persistent_cleanup(
                register, task_name="kairos-chat-protected-attach"
            )
            if outcome.cancellation is not None:
                raise outcome.cancellation
            if outcome.error is not None:
                raise outcome.error
            return self._turn

    async def detach(self):
        async with self._lock:
            if self._turn is not None:
                await protected_io(self._disconnect, self._turn)
                self._turn = None

    def _disconnect(self, turn):
        for attempt in range(5):
            try:
                self.flow.ledger.disconnect(turn)
            except sqlite3.OperationalError as exc:
                if not is_busy_error(exc) or attempt == 4:
                    raise
                time.sleep(0.01 * (attempt + 1))
            else:
                return

    async def close(self):
        self.closed.set()
        await self.detach()

    async def wait(self, session, request):
        while not self.closed.is_set():
            status = await asyncio.to_thread(self.flow.status, session, request.id)
            if status["state"] != "pending":
                return status["state"]
            try:
                await asyncio.wait_for(self.closed.wait(), timeout=0.1)
            except TimeoutError:
                continue
        return "interrupted_not_executed"


def _catalog_call(event, binding) -> bool:
    call = event.tool_call
    if call is None or call.name != "write_file":
        return False
    arguments = _body_arguments(call.arguments)
    return arguments == {"path": binding.target.relative, "content": TEMPLATE.decode()}


@asynccontextmanager
async def _protected_provider_stream(adapter, request):
    stream = adapter.stream(request)
    try:
        async with asyncio.timeout(90):
            yield stream
    finally:
        close = getattr(stream, "aclose", None)
        if callable(close):
            outcome = await run_persistent_cleanup(
                close, task_name="kairos-chat-protected-provider-close"
            )
            if outcome.cancellation is not None:
                raise outcome.cancellation
            if outcome.error is not None:
                raise outcome.error


async def protected_proposal(
    adapter, request, binding, observe_usage: Callable[[TokenUsage | None], None]
) -> bool:
    """Valida a proposta de catálogo sem propagar os eventos brutos do provedor."""
    count, accepted, finished = 0, False, False
    async with _protected_provider_stream(adapter, request) as stream:
        async for event in stream:
            if event.kind == "usage":
                observe_usage(event.usage)
            elif event.kind == "tool_call":
                count += 1
                accepted = count == 1 and not finished and _catalog_call(event, binding)
            elif event.kind == "finish":
                if finished:
                    accepted = False
                finished = True
                accepted &= event.finish_reason == "tool_calls"
    return accepted and finished


async def protected_text_reply(
    adapter, request, observe_usage: Callable[[TokenUsage | None], None]
) -> tuple[str, str | None, ProviderError | None]:
    """Retém somente o texto concluído e o uso de um turno sem ferramentas."""
    chunks, finish_reason = [], None
    try:
        async with _protected_provider_stream(adapter, request) as stream:
            async for event in stream:
                if event.kind == "tool_call":
                    raise ProviderError(ProviderErrorKind.INCOMPATIBLE, retryable=False)
                if event.kind == "usage":
                    observe_usage(event.usage)
                elif event.kind in {"text_delta", "delta"} and finish_reason is None:
                    chunks.append(event.text)
                elif event.kind == "finish" and finish_reason is None:
                    finish_reason = event.finish_reason
        text = "".join(chunks)
        if finish_reason not in {"stop", "length"} or not text.strip():
            raise ProviderError(ProviderErrorKind.INCOMPATIBLE, retryable=False)
    except ProviderError as exc:
        return "", None, exc
    except TimeoutError:
        return "", None, ProviderError(ProviderErrorKind.NETWORK, retryable=True)
    except Exception as exc:  # noqa: BLE001 - registrar apenas contexto sanitizado
        logger.warning("protected_provider_failed", extra={"error_type": type(exc).__name__})
        return "", None, ProviderError(ProviderErrorKind.INTERNAL, retryable=False)
    return text, finish_reason, None


def protected_result(state):
    messages = {
        "succeeded": "Arquivo do catálogo criado.",
        "not_executed": "Arquivo não criado; o destino não estava disponível.",
        "effect_unknown": "Efeito incerto. Nenhuma nova tentativa foi feita.",
        "denied": "Execução recusada ou prazo encerrado.",
    }
    return json.dumps({"status": state, "message": messages[state]}, ensure_ascii=False), messages[
        state
    ]
