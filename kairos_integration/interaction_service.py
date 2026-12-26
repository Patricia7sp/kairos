"""Orquestra um turno canônico sem conhecer seu transporte de entrada ou saída."""

from __future__ import annotations

import asyncio
import json
import logging
import sqlite3
import time
import uuid
from collections.abc import AsyncIterator, Awaitable, Callable, Mapping
from contextlib import aclosing, nullcontext, suppress
from contextvars import ContextVar
from dataclasses import asdict, dataclass, field, replace
from functools import partial
from pathlib import Path
from typing import Any

from kairos_integration.admission import InteractionAdmissionGate
from kairos_integration.chat_tools import (
    TOOL_APPROVAL_TIMEOUT_SECONDS,
    WEB_SEARCH_TOOLS,
    chat_tool_definitions,
    denied_tool_result,
    execute_chat_tool,
    needs_tool_approval,
)
from kairos_integration.cost_accounting import estimate_interaction_cost
from kairos_integration.interaction_contract import (
    InteractionCost,
    InteractionEnvelope,
    InteractionEvent,
    InteractionEventKind,
    InteractionPersistenceError,
    InteractionSelectionSnapshot,
    InteractionServiceError,
    InteractionToolResult,
)
from kairos_integration.learn_turn import LearnTurn
from kairos_integration.persistence import SQLiteAsyncInteractionPersistence
from kairos_integration.protected_chat import (
    ProtectedChatConnection,
    ProtectedModelUnavailable,
    protected_io,
    protected_proposal,
    protected_result,
    protected_text_reply,
)
from kairos_integration.retry import RetryPolicy
from kairos_integration.selection_context import SelectionContextLoader
from kairos_integration.skill_catalog_turn import SkillCatalogTurn, prepare_skill_catalog_turn
from kairos_integration.skill_context import render_skill_context, skill_display_metadata
from kairos_integration.spending import SpendingCall, SpendingGuard
from kairos_integration.turn_ownership import AsyncTurnLeaseBackend, SessionTurnOwnership
from kairos_observability.service_events import record_service_event_async
from kairos_providers import (
    AdapterRequest,
    CanonicalMessage,
    CanonicalToolCall,
    CatalogModel,
    ContentPart,
    ModelPrice,
    ModelSelectionResolver,
    ProviderError,
    ProviderErrorKind,
    ProviderEvent,
    ProviderModelRef,
    ResolvedModelSelection,
    TokenUsage,
    UnknownModelError,
)
from kairos_providers._async_cleanup import complete_cleanup, run_persistent_cleanup
from kairos_providers.contracts import SelectionReason
from kairos_providers.gateway import (
    PreparedProviderAdapter,
    ProviderBillingMetadata,
    ProviderGateway,
)
from kairos_skills.catalog import SkillCatalogError
from kairos_state.repositories import MessageRepository, SessionRepository, UsageRepository
from kairos_state.repositories.chat_approvals import (
    ChatApprovalCapacity,
    ChatApprovalDenied,
    protected_chat_session,
)
from kairos_state.repositories.skill_catalogs import SkillCatalogRepository
from kairos_tools.protected_chat_create import TEMPLATE
from kairos_tools.registry import registry

__all__ = ["InteractionService"]

logger = logging.getLogger(__name__)

#: Tetos de um turno do Chat. Ao atingi-los, o modelo recebe uma última chamada, sem ferramentas.
MAX_TOOL_ROUNDS = 4
MAX_TOOL_CALLS = 8


async def _finish_provider_stream(
    provider_stream: AsyncIterator[ProviderEvent],
    primary: BaseException | None,
) -> None:
    """Finish one provider iterator before restoring its primary unwind signal."""
    close = getattr(provider_stream, "aclose", None)
    cleanup_error: BaseException | None = None
    cleanup_cancel: asyncio.CancelledError | None = None

    if callable(close):
        outcome = await run_persistent_cleanup(
            close,
            task_name="kairos-provider-stream-close",
        )
        cleanup_error = outcome.error
        cleanup_cancel = outcome.cancellation

    unwind = primary if primary is not None else cleanup_cancel
    if cleanup_error is not None:
        if isinstance(cleanup_error, (KeyboardInterrupt, SystemExit)):
            raise cleanup_error
        if unwind is None:
            raise cleanup_error
        logger.error(
            "falha ao fechar iterador do provider; preservando desenrolamento primário",
            exc_info=(type(cleanup_error), cleanup_error, cleanup_error.__traceback__),
        )
    if unwind is not None:
        raise unwind from cleanup_error


#: Quais `ProviderEvent.kind` são delta de texto e quais são de reasoning.
#: Fonte única: o acumulador soma com elas e o observador de stream despacha com
#: elas. Um segundo lugar decidindo "delta é o quê" é o começo de divergência
#: entre o que o usuário leu e o que o plugin viu.
_TEXT_DELTA_KINDS = frozenset({"text_delta", "delta"})
_REASONING_DELTA_KINDS = frozenset({"reasoning_delta", "reasoning"})

#: kind de evento -> kind de stream, no vocabulário do payload do hook.
_STREAM_DELTA_KINDS: dict[str, str] = {
    **{kind: "text" for kind in _TEXT_DELTA_KINDS},
    **{kind: "reasoning" for kind in _REASONING_DELTA_KINDS},
}


@dataclass
class TurnAccumulator:
    """Estado mutável de um único stream, nunca exposto às superfícies."""

    text: str = ""
    reasoning: str = ""
    tool_calls: list[CanonicalToolCall] = field(default_factory=list)
    usage: TokenUsage | None = None
    finish_reason: str | None = None
    attempts: int = 0
    error: ProviderError | InteractionServiceError | None = None
    spending: SpendingCall | None = None

    def accept(self, event: ProviderEvent) -> None:
        if event.kind in _TEXT_DELTA_KINDS:
            self.text += event.text
        elif event.kind in _REASONING_DELTA_KINDS:
            self.reasoning += event.reasoning
        elif event.kind == "tool_call" and event.tool_call is not None:
            self.tool_calls.append(event.tool_call)
        elif event.kind == "finish":
            self.finish_reason = event.finish_reason

    def add_attempt_usage(self, usage: TokenUsage | None) -> None:
        """Accumulate one final provider snapshot per completed attempt."""
        if usage is None:
            return
        if self.usage is None:
            self.usage = usage
            return
        self.usage = TokenUsage(
            input_tokens=self.usage.input_tokens + usage.input_tokens,
            output_tokens=self.usage.output_tokens + usage.output_tokens,
            cache_read_tokens=self.usage.cache_read_tokens + usage.cache_read_tokens,
            reasoning_tokens=self.usage.reasoning_tokens + usage.reasoning_tokens,
            cache_write_tokens=self.usage.cache_write_tokens + usage.cache_write_tokens,
            cost_usd=(
                None
                if self.usage.cost_usd is None or usage.cost_usd is None
                else self.usage.cost_usd + usage.cost_usd
            ),
        )


@dataclass(frozen=True)
class _StreamTerminal:
    """Desfecho do produtor. O último evento vai pela fila, não por aqui."""

    error: BaseException | None = None


class InteractionService:
    """Executa, transmite e persiste um turno com uma seleção já congelada."""

    def __init__(
        self,
        *,
        gateway: ProviderGateway,
        resolver: ModelSelectionResolver,
        context_loader: SelectionContextLoader,
        sessions: SessionRepository,
        messages: MessageRepository,
        usage: UsageRepository,
        persistence: SQLiteAsyncInteractionPersistence | None = None,
        skill_catalog_home: Path | None = None,
        skill_catalogs: SkillCatalogRepository | None = None,
        billing_base_url: str = "",
        billing_mode: str = "unknown",
        retry_policy: RetryPolicy | None = None,
        turn_leases: AsyncTurnLeaseBackend | None = None,
        turn_lease_poll_interval: float = 0.01,
        turn_lease_ttl_seconds: float = 300,
        turn_lease_refresh_interval: float | None = None,
        turn_lease_release_max_attempts: int = 5,
        turn_lease_clock: Callable[[], float] | None = None,
        turn_lease_sleep: Callable[[float], Awaitable[None]] | None = None,
        admission: InteractionAdmissionGate | None = None,
        event_home: Path | None = None,
        chat_sandbox: Any | None = None,
        hooks: Any | None = None,
        stream_hooks: Any | None = None,
        identity: Callable[[InteractionEnvelope, CatalogModel | None], str] | None = None,
        spending: SpendingGuard | None = None,
    ) -> None:
        self._spending = spending
        self._gateway = gateway
        self._resolver = resolver
        self._context_loader = context_loader
        self._sessions = sessions
        self._messages = messages
        self._usage = usage
        self._persistence = persistence
        self._skill_catalog_home = skill_catalog_home
        self._skill_catalogs = skill_catalogs
        self._turn_catalog: ContextVar[SkillCatalogTurn | None] = ContextVar(
            f"kairos-turn-catalog-{id(self)}", default=None
        )
        self._turn_catalog_skip: ContextVar[str | None] = ContextVar(
            f"kairos-turn-catalog-skip-{id(self)}", default=None
        )
        self._billing_base_url = billing_base_url
        self._billing_mode = billing_mode
        self._retry_policy = retry_policy or RetryPolicy()
        self._admission = admission
        self._event_home = event_home
        self._tool_approvals: dict[str, tuple[str, asyncio.Future[str]]] = {}
        self._creation_approvals: dict[str, LearnTurn] = {}
        self._turn_learn: ContextVar[LearnTurn | None] = ContextVar(
            f"kairos-turn-learn-{id(self)}", default=None
        )
        self._identity = identity
        self._turn_identity: ContextVar[str | None] = ContextVar(
            f"kairos-turn-identity-{id(self)}", default=None
        )
        self._chat_sandbox = chat_sandbox
        self._hooks = hooks
        # D-PLUG.7: a família stream é despachante, não emitter. São objetos
        # diferentes porque o modo de despacho é diferente — um enfileira sem
        # `await`, o outro espera o callback. `Any` pela mesma razão de `hooks`.
        self._stream_hooks = stream_hooks
        self._turn_stream_hooks: ContextVar[Any | None] = ContextVar(
            f"kairos-stream-observers-{id(self)}", default=None
        )
        ownership_options = {}
        if turn_lease_clock is not None:
            ownership_options["clock"] = turn_lease_clock
        if turn_lease_sleep is not None:
            ownership_options["sleep"] = turn_lease_sleep
        self._turn_ownership = SessionTurnOwnership(
            turn_leases,
            poll_interval=turn_lease_poll_interval,
            ttl_seconds=turn_lease_ttl_seconds,
            refresh_interval=turn_lease_refresh_interval,
            release_max_attempts=turn_lease_release_max_attempts,
            **ownership_options,
        )

    async def stream(self, envelope: InteractionEnvelope) -> AsyncIterator[InteractionEvent]:
        """Executa exatamente uma seleção e transmite seus eventos normalizados."""
        if protected_chat_session(envelope.conversation_id):
            yield InteractionEvent.turn_error(
                InteractionServiceError(
                    "protected_transport",
                    "Conversa protegida indisponível neste transporte.",
                    retryable=False,
                )
            )
            return
        if self._admission is None:
            async with aclosing(self._stream_with_owned_producer(envelope)) as stream:
                async for event in stream:
                    yield event
            return
        async with (
            self._admission.admit(),
            aclosing(self._stream_with_owned_producer(envelope)) as stream,
        ):
            async for event in stream:
                yield event

    async def stream_protected(
        self, envelope: InteractionEnvelope, connection: ProtectedChatConnection
    ) -> AsyncIterator[InteractionEvent]:
        """Turno isolado do pipeline de ferramentas/observadores legado."""
        session = envelope.conversation_id
        try:
            if envelope.source != "web" or envelope.workspace is not None:
                raise ChatApprovalDenied()
            binding = connection.bind(session)
            admission = self._admission.admit() if self._admission is not None else nullcontext()
            terminal = None
            async with admission, self._turn_ownership.acquire(session, "web") as lease:
                try:
                    async with aclosing(
                        self._stream_protected_turn(envelope, connection, binding, lease)
                    ) as events:
                        async for event in events:
                            if event.kind is InteractionEventKind.TURN_END:
                                terminal = event
                            else:
                                yield event
                finally:
                    await connection.detach()
            if terminal is None:
                raise RuntimeError("Turno protegido terminou sem evento final.")
            yield terminal
        except ProtectedModelUnavailable:
            yield InteractionEvent.turn_error(
                InteractionServiceError(
                    "protected_model_unavailable",
                    "Modelo selecionado indisponível. Escolha um modelo na página Modelos.",
                    retryable=False,
                )
            )
        except ChatApprovalDenied:
            yield InteractionEvent.turn_error(
                InteractionServiceError(
                    "approval_not_found",
                    "Pedido protegido indisponível ou não autorizado.",
                    retryable=False,
                )
            )
        except ChatApprovalCapacity as exc:
            yield InteractionEvent.turn_error(
                InteractionServiceError(
                    "approval_capacity",
                    str(exc),
                    retryable=False,
                )
            )
        except Exception as exc:  # noqa: BLE001 - erros brutos não cruzam esta fronteira
            if not envelope.tools and isinstance(exc, ProviderError):
                error = InteractionServiceError(
                    f"provider_{exc.kind}", f"Provedor: {exc.message}.", retryable=exc.retryable
                )
            else:
                logger.warning(
                    "protected_chat_turn_failed", extra={"error_type": type(exc).__name__}
                )
                error = InteractionServiceError(
                    "protected_unavailable",
                    "Turno protegido indisponível. Consulte o estado antes de tentar novamente.",
                    retryable=False,
                )
            yield InteractionEvent.turn_error(error)

    async def _stream_protected_turn(self, envelope, connection, binding, lease):
        session = envelope.conversation_id
        turn = await connection.attach(lease) if envelope.tools else None
        if turn is None:
            await connection.flow.verify_text_binding(session, binding)
        binding = await connection.flow.binding_for_turn(binding)
        started = time.monotonic()
        prepared = self._prepare(binding.model)
        snapshot = InteractionSelectionSnapshot(
            ref=binding.model, reason=SelectionReason.PROTECTED_BINDING, parameters={}
        )
        selection = ResolvedModelSelection(ref=binding.model, reason=snapshot.reason)
        request = AdapterRequest(
            model=binding.model,
            tools=binding.tools() if turn is not None else (),
            parameters=snapshot.parameters,
            messages=(
                CanonicalMessage(
                    role="user",
                    content=(ContentPart(kind="text", value=envelope.content),),
                ),
            ),
        )
        yield InteractionEvent.turn_start(snapshot, session)
        adapter = prepared.create_adapter()
        safe_result = TurnAccumulator(attempts=1)

        def observe_usage(usage: TokenUsage | None) -> None:
            if usage is not None:
                safe_result.usage = usage

        try:
            finish_reason = "stop"
            provider_error = None
            if turn is None:
                reply, finish_reason, provider_error = await protected_text_reply(
                    adapter, request, observe_usage
                )
                result = InteractionEvent(
                    kind=InteractionEventKind.DELTA, conversation_id=session, text=reply
                )
            else:
                allowed = await protected_proposal(adapter, request, binding, observe_usage)
                if allowed:
                    approval = await protected_io(
                        connection.flow.writer.prepare, turn, binding.target, TEMPLATE
                    )
                    call = CanonicalToolCall(id=approval.id, name="write_file", arguments="{}")
                    yield InteractionEvent(
                        kind=InteractionEventKind.TOOL_CALL,
                        conversation_id=session,
                        tool_call=call,
                    )
                    yield replace(
                        InteractionEvent.tool_approval_request(approval.id, call, session),
                        approval_summary=binding.summary(approval.expires_at),
                    )
                    state = await self._protected_effect(connection, turn, approval, binding)
                    output, reply = protected_result(state)
                    result = InteractionEvent.from_tool_result(
                        InteractionToolResult(call.id, output, is_error=state != "succeeded"),
                        session,
                    )
                else:
                    _, reply = protected_result("denied")
                    result = InteractionEvent(
                        kind=InteractionEventKind.DELTA, conversation_id=session, text=reply
                    )
        except (Exception, asyncio.CancelledError, GeneratorExit) as exc:
            await complete_cleanup(
                partial(
                    self._record_failed_protected_round,
                    session,
                    selection,
                    prepared,
                    safe_result,
                    cancelled=isinstance(exc, (asyncio.CancelledError, GeneratorExit)),
                    round_started=started,
                ),
                task_name="kairos-chat-protected-failed-round",
            )
            raise
        safe_result.text = reply
        safe_result.finish_reason = finish_reason
        safe_result.error = provider_error
        cost = estimate_interaction_cost(
            prepared.price, safe_result.usage, safe_result.attempts, prepared.cost_source
        )
        await complete_cleanup(
            partial(
                self._commit_provider_round,
                session,
                selection,
                prepared,
                safe_result,
                cost=cost,
                turn_accounting={},
                source="web",
                round_started=started,
            ),
            task_name="kairos-chat-protected-round-commit",
        )
        if provider_error is not None:
            raise provider_error
        yield result
        yield InteractionEvent.turn_end(finish_reason)

    async def _record_failed_protected_round(
        self,
        session: str,
        selection: ResolvedModelSelection,
        prepared: PreparedProviderAdapter | _LegacyPreparedAdapter,
        accumulator: TurnAccumulator,
        *,
        cancelled: bool,
        round_started: float,
    ) -> None:
        if cancelled:
            await self._record_interrupted_round(
                session,
                selection,
                prepared,
                accumulator,
                totals=TurnAccumulator(),
                costs=[],
                event_code="chat.cancelled",
                source="web",
                round_started=round_started,
            )
            return

        cost = estimate_interaction_cost(
            prepared.price, accumulator.usage, accumulator.attempts, prepared.cost_source
        )
        await self._persist_provider_usage(session, selection, prepared, accumulator, cost)

    @staticmethod
    async def _protected_effect(connection, turn, approval, binding):
        decision = await connection.wait(turn.lease.session, approval)
        if decision != "allowed" or connection.closed.is_set():
            return "denied"
        try:
            return await protected_io(
                connection.flow.writer.execute, turn, approval.id, binding.target
            )
        except ChatApprovalDenied:
            return "denied"
        except (OSError, sqlite3.Error):
            return "effect_unknown"

    async def _stream_with_owned_producer(
        self, envelope: InteractionEnvelope
    ) -> AsyncIterator[InteractionEvent]:
        """Own the demand-paced producer until the last event or explicit close."""
        demand: asyncio.Queue[None] = asyncio.Queue(maxsize=1)
        events: asyncio.Queue[InteractionEvent] = asyncio.Queue(maxsize=1)
        producer = asyncio.create_task(
            self._produce_owned(envelope, demand, events),
            name=f"kairos-interaction-turn:{envelope.conversation_id}",
        )
        try:
            while True:
                await demand.put(None)
                event_task = asyncio.create_task(events.get())
                try:
                    done, _ = await asyncio.wait(
                        {event_task, producer}, return_when=asyncio.FIRST_COMPLETED
                    )
                    if event_task in done:
                        yield event_task.result()
                        continue
                    terminal = producer.result()
                finally:
                    if not event_task.done():
                        event_task.cancel()
                        with suppress(asyncio.CancelledError):
                            await event_task
                if terminal.error is not None:
                    raise terminal.error
                return
        finally:
            if not producer.done():
                producer.cancel()
                with suppress(asyncio.CancelledError):
                    await producer
            elif not producer.cancelled():
                error = producer.exception()
                if isinstance(error, (KeyboardInterrupt, SystemExit)):
                    raise error

    async def _turn_security(self, envelope: InteractionEnvelope):
        """O Chat comum não atesta um projeto nem uma revisão de política."""
        if self._event_home is None or not (
            envelope.tools
            or envelope.workspace
            or envelope.learn_request
            or envelope.skills_catalog
            or envelope.skills_catalog_auto
            or envelope.web_search
        ):
            return nullcontext()
        return await asyncio.to_thread(
            self._chat_security_context, Path(self._event_home), envelope.conversation_id
        )

    @staticmethod
    def _chat_security_context(home: Path, conversation_id: str):
        from kairos_observability.security_journal import reference_digest
        from kairos_security.events import SecurityContext, config_revision, security_context

        try:
            session = reference_digest(home, {"chat_session": conversation_id})
            denial_scope = "chat-" + session
        except (OSError, ValueError) as exc:
            # A indisponibilidade do diário não muda a decisão de acesso.
            logger.warning(
                "chat_security_reference_unavailable", extra={"error_type": type(exc).__name__}
            )
            session = "temporary-" + uuid.uuid4().hex
            denial_scope = "chat-temporary"
        return security_context(
            SecurityContext(
                home=home,
                session_id="chat-" + session,
                task_id="turn-" + uuid.uuid4().hex,
                project_id="chat-unassigned-" + session,
                denial_scope=denial_scope,
                policy_revision="unknown",
                config_revision=config_revision(home),
            )
        )

    async def _produce_owned(
        self,
        envelope: InteractionEnvelope,
        demand: asyncio.Queue[None],
        events: asyncio.Queue[InteractionEvent],
    ) -> _StreamTerminal:
        from kairos_tools.workspace import workspace_scope

        try:
            with await self._turn_security(envelope), workspace_scope(envelope.workspace):
                return await self._produce_workspace_owned(envelope, demand, events)
        except OSError:
            return _StreamTerminal(
                error=InteractionServiceError(
                    "workspace",
                    "Workspace indisponível; escolha um diretório existente sem links.",
                    retryable=False,
                )
            )

    async def _produce_workspace_owned(
        self,
        envelope: InteractionEnvelope,
        demand: asyncio.Queue[None],
        events: asyncio.Queue[InteractionEvent],
    ) -> _StreamTerminal:
        dispatcher = self._stream_hooks
        if dispatcher is not None and hasattr(dispatcher, "for_turn"):
            dispatcher = dispatcher.for_turn()
        token = self._turn_stream_hooks.set(dispatcher)
        try:
            terminal_event = None
            async with self._turn_ownership.acquire(envelope.conversation_id, envelope.source):
                await self._ensure_session(envelope)
                async with aclosing(self._stream_owned(envelope)) as owned_stream:
                    while True:
                        await demand.get()
                        try:
                            event = await anext(owned_stream)
                        except StopAsyncIteration:
                            return _StreamTerminal()
                        if event.kind in {"turn_end", "turn_error"}:
                            terminal_event = event
                            break
                        await events.put(event)
            if terminal_event is not None:
                await events.put(terminal_event)
            return _StreamTerminal()
        except Exception as exc:  # noqa: BLE001 - transporta falha pelo limite do iterador
            return _StreamTerminal(error=exc)
        finally:
            try:
                drain = await run_persistent_cleanup(
                    self._drain_stream_observers,
                    task_name="kairos-stream-hook-drain",
                )
                if drain.error is not None:
                    logger.warning("falha ao drenar observadores de stream do turno")
                if drain.cancellation is not None:
                    raise drain.cancellation
            finally:
                self._turn_stream_hooks.reset(token)

    async def _prepare_turn_catalog(
        self, envelope: InteractionEnvelope
    ) -> tuple[InteractionSelectionSnapshot | None, SkillCatalogTurn | None, str | None]:
        """Na Web as skills são um complemento: a conversa segue sem elas.

        A CLI mantém a recusa, porque lá existe `--no-skills-catalog` à mão.
        """
        try:
            return await self._prepare_catalog(envelope)
        except InteractionServiceError as error:
            if envelope.source != "web" or error.error_kind != "skills_catalog":
                raise
            logger.warning("chat_skill_catalog_unavailable", extra={"reason": error.message})
            return None, None, "unavailable"

    async def _prepare_catalog(
        self, envelope: InteractionEnvelope
    ) -> tuple[InteractionSelectionSnapshot | None, SkillCatalogTurn | None, str | None]:
        if not (envelope.skills_catalog or envelope.skills_catalog_auto):
            return None, None, None
        selection = self._resolve_snapshot(envelope)
        if envelope.skills_catalog_auto and not self._catalog_model_supports_tools(selection.ref):
            return selection, None, "model_tools_unavailable"
        self._require_catalog_model(selection.ref)
        if self._skill_catalog_home is None:
            raise InteractionServiceError(
                "skills_catalog", "Home do catálogo não configurado.", retryable=False
            )
        try:
            catalog = await prepare_skill_catalog_turn(
                envelope,
                home=self._skill_catalog_home,
                repository=self._skill_catalogs,
                persistence=self._persistence,
                allow_empty=envelope.skills_catalog_auto,
            )
        except SkillCatalogError as exc:
            raise InteractionServiceError("skills_catalog", str(exc), retryable=False) from None
        if catalog is None and envelope.skills_catalog:
            raise InteractionServiceError(
                "skills_catalog", "Catálogo exigido indisponível.", retryable=False
            )
        return selection, catalog, "empty" if catalog is None else None

    async def _stream_owned(self, envelope: InteractionEnvelope) -> AsyncIterator[InteractionEvent]:
        from kairos_tools.skill_create import skill_creation_scope

        learn = None
        if envelope.learn_request is not None:
            if self._skill_catalog_home is None:
                raise InteractionServiceError(
                    "learn", "Home de skills indisponível.", retryable=False
                )

            def guard():
                if self._turn_ownership.is_lost():
                    from kairos_skills.mutation_contract import SkillMutationError

                    raise SkillMutationError("denied", "Posse do turno perdida.")

            learn = LearnTurn(
                home=self._skill_catalog_home,
                session_id=envelope.conversation_id,
                request=envelope.learn_request,
                guard=guard,
            )
        token = self._turn_learn.set(learn)
        try:
            with skill_creation_scope(learn.capability if learn is not None else None):
                async with aclosing(self._stream_catalog_owned(envelope)) as stream:
                    async for event in stream:
                        yield event
        finally:
            if learn is not None:
                learn.close()
            self._turn_learn.reset(token)

    async def _stream_catalog_owned(
        self, envelope: InteractionEnvelope
    ) -> AsyncIterator[InteractionEvent]:
        from kairos_tools.skill_view import skill_catalog_scope

        if envelope.learn_request is not None:
            envelope = replace(envelope, skills_catalog=False, skills_catalog_auto=False)
            initial_snapshot, catalog, skip_reason = None, None, None
        else:
            initial_snapshot, catalog, skip_reason = await self._prepare_turn_catalog(envelope)
        if envelope.skills_catalog_auto:
            envelope = replace(
                envelope, skills_catalog=catalog is not None, skills_catalog_auto=False
            )

        async def view(*args, **kwargs):
            if catalog is None or self._turn_ownership.is_lost():
                raise SkillCatalogError(
                    "Capacidade de leitura encerrada; posse do turno indisponível."
                )
            page = await catalog.view(*args, **kwargs)
            if self._turn_ownership.is_lost():
                raise SkillCatalogError(
                    "Capacidade de leitura encerrada; posse do turno indisponível."
                )
            return page

        token = self._turn_catalog.set(catalog)
        skip_token = self._turn_catalog_skip.set(skip_reason)
        try:
            with skill_catalog_scope(view if catalog is not None else None):
                async with aclosing(self._stream_owned_loop(envelope, initial_snapshot)) as stream:
                    async for event in stream:
                        yield event
        finally:
            if catalog is not None:
                catalog.close()
            self._turn_catalog.reset(token)
            self._turn_catalog_skip.reset(skip_token)

    async def _stream_owned_loop(
        self,
        envelope: InteractionEnvelope,
        initial_snapshot: InteractionSelectionSnapshot | None = None,
    ) -> AsyncIterator[InteractionEvent]:
        """Own the complete loop and close pending calls even on disconnect."""
        await self._repair_incomplete_tools(envelope.conversation_id)
        primary: BaseException | None = None
        desfecho = "turn_end"
        try:
            async with aclosing(self._stream_tool_turn(envelope, initial_snapshot)) as stream:
                async for event in stream:
                    if event.kind == "turn_error":
                        desfecho = "turn_error"
                    yield event
        except GeneratorExit:
            # Fechamento normal do async generator: o consumidor parou de iterar
            # depois do `turn_end` (ou o loop do turno desligou), e o `aclose`
            # injeta `GeneratorExit` aqui. Não é falha do turno — tratá-lo como
            # `interrompido` mentiria no `outcome` que o observador recebe — e não
            # pode ser engolido: o protocolo de finalização exige propagação.
            raise
        except BaseException as exc:
            primary = exc
            desfecho = "interrompido"
            raise
        finally:
            # Um observador de plugin precisa do fim do turno mesmo quando ele
            # termina em erro ou em desconexão — é nesse desfecho que a
            # telemetria dele vale. Isolado pelo mesmo padrão de cleanup
            # persistente do resto do arquivo: hook de terceiro não vira a causa
            # do turno, nem substitui a falha primária.
            hook_outcome = await run_persistent_cleanup(
                lambda: self._plugin_hook(
                    "on_session_end",
                    conversation_id=envelope.conversation_id,
                    source=envelope.source,
                    profile=envelope.profile,
                    outcome=desfecho,
                ),
                task_name="kairos-plugin-hook-session-end",
            )
            # D-PLUG.6: a falha do hook — inclusive um `CancelledError` levantado
            # dentro do callback — vira log. O `turn_end` já foi emitido, e um
            # observador de terceiro que chega atrasado descreve o que
            # aconteceu; não decide o que acontece.
            #
            # `outcome.cancellation` é outra coisa e sai como sempre saiu: é o
            # cancelamento de **quem aguarda** (`run_persistent_cleanup` shielda
            # o cleanup e recolhe o cancelamento do waiter), não a voz do plugin.
            # Engolir esse sim é que quebraria `wait_for`/TaskGroup para quem
            # cancela o turno de fora.
            if hook_outcome.error is not None:
                logger.warning(
                    "hook on_session_end falhou; turno preservado",
                    exc_info=(
                        type(hook_outcome.error),
                        hook_outcome.error,
                        hook_outcome.error.__traceback__,
                    ),
                )
            if hook_outcome.cancellation is not None and primary is None:
                raise hook_outcome.cancellation
            outcome = await run_persistent_cleanup(
                lambda: self._repair_incomplete_tools(envelope.conversation_id),
                task_name="kairos-chat-tool-history-close",
            )
            if outcome.error is not None:
                if primary is None:
                    raise outcome.error
                logger.error("falha ao fechar resultados pendentes de ferramentas")
            if outcome.cancellation is not None and primary is None:
                raise outcome.cancellation

    async def _plugin_hook(self, hook: str, **payload: Any) -> None:
        """Despacha um hook de plugin, se houver emitter; sem plugins, não é caminho.

        O `Any` evita cortar o ciclo entre a camada de integração e a unit de
        plugins no import (mesma convenção de `chat_sandbox`). Sem emitter
        — instalação sem plugins — a chamada é um `is None` e nada mais: o
        emitter não paga custo em request que ninguém escuta.
        """
        emitter = self._hooks
        if emitter is None:
            return
        await emitter.emit(hook, **payload)

    def _observe_stream(self, hook: str, **payload: Any) -> None:
        """Enfileira um hook da família stream. **Síncrono, sem `await`.**

        É o ponto exato do RF-08: o caminho do token chama isto e segue. Se
        esta função esperasse o callback, um plugin lento passaria a ditar o
        ritmo do stream de cada usuário com plugin instalado.
        """
        dispatcher = self._turn_stream_hooks.get()
        if dispatcher is None:
            return
        dispatcher.enqueue(hook, **payload)

    async def _drain_stream_observers(self) -> None:
        dispatcher = self._turn_stream_hooks.get()
        if dispatcher is None:
            return
        await dispatcher.aclose()

    def _observe_stream_delta(
        self,
        provider_event: ProviderEvent,
        base: Mapping[str, Any],
        attempt: int,
    ) -> None:
        """Enfileira `on_stream_delta` para texto e reasoning, e só para esses.

        `tool_call` e `finish` não são delta de stream: quem observa a
        progressão do texto não quer o argumento de uma ferramenta no meio, e
        `finish` já chega inteiro pelo `on_stream_end`. Instalação sem
        observador sai antes do dict — o caminho do token não aloca por token.
        """
        kind = _STREAM_DELTA_KINDS.get(provider_event.kind)
        if kind is None:
            return
        dispatcher = self._turn_stream_hooks.get()
        if dispatcher is None or not dispatcher.listening("on_stream_delta"):
            return
        delta = provider_event.reasoning if kind == "reasoning" else provider_event.text
        if not delta:
            return
        self._observe_stream(
            "on_stream_delta",
            **base,
            attempt=attempt,
            delta=delta,
            kind=kind,
        )

    async def _stream_tool_turn(
        self,
        envelope: InteractionEnvelope,
        initial_snapshot: InteractionSelectionSnapshot | None = None,
    ) -> AsyncIterator[InteractionEvent]:
        snapshot, prepared, selection, request = await self._prepare_turn(
            envelope, snapshot=initial_snapshot
        )
        # Depois de `_prepare_turn`: a sessão existe quando o observador é
        # avisado. `on_session_start` com a sessão ainda por criar seria um hook
        # que mente sobre o estado que o callback vai ler.
        await self._plugin_hook(
            "on_session_start",
            conversation_id=envelope.conversation_id,
            source=envelope.source,
            profile=envelope.profile,
        )
        yield InteractionEvent.turn_start(snapshot, envelope.conversation_id)
        if notice := self._catalog_notice(envelope.conversation_id):
            yield notice
        totals = TurnAccumulator()
        costs: list[InteractionCost] = []
        accumulator = TurnAccumulator()
        tool_rounds = 0
        executed_calls: list[str] = []
        turn_tools = request.tools
        enabled_names = frozenset(tool["function"]["name"] for tool in turn_tools)
        while True:
            round_started = time.monotonic()
            await self._plugin_hook(
                "pre_llm_call",
                conversation_id=envelope.conversation_id,
                provider=selection.ref.provider,
                model=selection.ref.model,
                source=envelope.source,
                round_index=tool_rounds,
            )
            async with aclosing(
                self._stream_accountable_round(
                    envelope.conversation_id,
                    selection,
                    prepared,
                    request,
                    accumulator,
                    totals=totals,
                    costs=costs,
                    source=envelope.source,
                    round_started=round_started,
                    stream_payload={
                        "conversation_id": envelope.conversation_id,
                        "provider": selection.ref.provider,
                        "model": selection.ref.model,
                        "source": envelope.source,
                        "round_index": tool_rounds,
                    },
                )
            ) as stream:
                async for event in stream:
                    yield event
            error = accumulator.error
            await self._plugin_hook(
                "post_llm_call",
                conversation_id=envelope.conversation_id,
                provider=selection.ref.provider,
                model=selection.ref.model,
                source=envelope.source,
                round_index=tool_rounds,
                outcome="failed" if error is not None else "completed",
                error_kind=_error_kind(error),
            )
            cost = estimate_interaction_cost(
                prepared.price,
                accumulator.usage,
                accumulator.attempts,
                prepared.cost_source,
            )
            totals.add_attempt_usage(accumulator.usage)
            costs.append(cost)
            total_cost = _combined_cost(costs)
            turn_accounting = {
                f"turn_{key}": value
                for key, value in self._turn_display_metadata(totals.usage, total_cost).items()
            }
            outcome = await run_persistent_cleanup(
                partial(
                    self._commit_provider_round,
                    envelope.conversation_id,
                    selection,
                    prepared,
                    accumulator,
                    cost=cost,
                    turn_accounting=turn_accounting,
                    source=envelope.source,
                    round_started=round_started,
                ),
                task_name="kairos-provider-round-commit",
            )
            if outcome.cancellation is not None:
                raise outcome.cancellation from outcome.error
            if outcome.error is not None:
                logger.error("falha ao persistir resposta e contabilidade da chamada")
                yield InteractionEvent.turn_error(InteractionPersistenceError())
                return
            if totals.usage is not None or _cost_is_present(total_cost):
                yield InteractionEvent(kind="usage", usage=totals.usage, cost=total_cost)
            if error is not None:
                yield InteractionEvent.turn_error(error)
                return
            if not accumulator.tool_calls:
                yield InteractionEvent.turn_end(accumulator.finish_reason)
                return

            limit_error = None
            if not (
                envelope.tools
                or envelope.web_search
                or envelope.skills_catalog
                or envelope.learn_request is not None
            ):
                limit_error = InteractionServiceError(
                    "tools_disabled",
                    "as ferramentas estão desligadas para este turno",
                    retryable=False,
                )
            elif tool_rounds >= MAX_TOOL_ROUNDS or len(executed_calls) >= MAX_TOOL_CALLS:
                limit_error = InteractionServiceError(
                    "tool_limit",
                    "limite de ferramentas deste turno atingido",
                    retryable=False,
                )
            async with aclosing(
                self._execute_tool_calls(
                    envelope.conversation_id,
                    selection,
                    accumulator.tool_calls,
                    executed_calls,
                    limit_error,
                    enabled_names,
                    source=envelope.source,
                )
            ) as stream:
                async for event in stream:
                    yield event
            if limit_error is not None:
                yield InteractionEvent.turn_error(limit_error)
                return
            tool_rounds += 1
            request = replace(
                request,
                messages=self._request_messages(envelope.conversation_id),
                tools=(
                    turn_tools
                    if tool_rounds < MAX_TOOL_ROUNDS and len(executed_calls) < MAX_TOOL_CALLS
                    else ()
                ),
            )
            accumulator = TurnAccumulator()

    async def _commit_provider_round(
        self,
        conversation_id: str,
        selection: ResolvedModelSelection,
        prepared: PreparedProviderAdapter | _LegacyPreparedAdapter,
        accumulator: TurnAccumulator,
        *,
        cost: InteractionCost,
        turn_accounting: dict[str, object],
        source: str,
        round_started: float,
    ) -> None:
        # A contabilidade deve ser gravada mesmo se o histórico falhar.
        try:
            if not self._turn_ownership.is_lost():
                if accumulator.error is None:
                    await self._persist_assistant(
                        conversation_id,
                        accumulator,
                        selection,
                        cost,
                        turn_accounting=turn_accounting,
                    )
                else:
                    await self._persist_error(
                        conversation_id,
                        accumulator,
                        selection,
                        cost,
                        accumulator.error,
                        turn_accounting=turn_accounting,
                    )
        finally:
            await self._persist_provider_usage(
                conversation_id, selection, prepared, accumulator, cost
            )

        await self._observe_round(
            accumulator,
            "chat.failed" if accumulator.error else "chat.completed",
            meta=self._chat_event_meta(
                conversation_id=conversation_id,
                source=source,
                round_started=round_started,
                event_code="chat.failed" if accumulator.error else "chat.completed",
                error_kind=_error_kind(accumulator.error),
            ),
        )

    async def _execute_tool_calls(  # noqa: PLR0917
        self,
        conversation_id: str,
        selection: ResolvedModelSelection,
        calls: list[CanonicalToolCall],
        executed_calls: list[str],
        limit_error: InteractionServiceError | None,
        enabled_names: frozenset[str],
        source: str,
    ) -> AsyncIterator[InteractionEvent]:
        from kairos_security.events import tool_call_ref

        for call in calls:
            if limit_error is not None:
                result = _tool_error(call.id, limit_error.message)
            elif len(executed_calls) >= MAX_TOOL_CALLS:
                # O excedente não derruba o turno: o modelo ainda responde com o que obteve.
                result = _tool_error(
                    call.id, "limite de ferramentas atingido; responda com os resultados já obtidos"
                )
            elif call.name not in enabled_names:
                result = _tool_error(call.id, "ferramenta não habilitada para este turno")
            else:
                executed_calls.append(call.id)
                sandbox = self._chat_sandbox
                call_ref = tool_call_ref(call.id)

                def dispatch(
                    name: str,
                    arguments: dict[str, Any] | None = None,
                    sandbox=sandbox,
                    tool_call_id=call_ref,
                ) -> Any:
                    if sandbox is None:
                        return registry.dispatch(name, arguments, tool_call_id=tool_call_id)
                    return sandbox.dispatch(
                        conversation_id, name, arguments, tool_call_id=tool_call_id
                    )

                if call.name == "skill_create":
                    async with aclosing(
                        self._execute_skill_creation(
                            call, conversation_id, source, selection, dispatch
                        )
                    ) as stream:
                        async for event in stream:
                            yield event
                    continue
                elif needs_tool_approval(call.name, call.arguments):
                    approval_id, future = self._open_approval(conversation_id)
                    yield InteractionEvent.tool_approval_request(approval_id, call, conversation_id)
                    decision = await self._await_approval(
                        approval_id, future, call.name, conversation_id
                    )
                    if decision != "allow":
                        result = denied_tool_result(call)
                    else:
                        result = await self._run_tool_with_hooks(
                            call, dispatch, conversation_id, source
                        )
                    await self._observe_tool(
                        call, result, conversation_id=conversation_id, source=source
                    )
                else:
                    result = await self._run_tool_with_hooks(
                        call, dispatch, conversation_id, source
                    )
                    await self._observe_tool(
                        call, result, conversation_id=conversation_id, source=source
                    )
            await self._persist_tool_result(conversation_id, call, result, selection)
            yield InteractionEvent.from_tool_result(result, conversation_id)

    async def _execute_skill_creation(self, call, conversation_id, source, selection, dispatch):
        from kairos_skills.mutation_contract import SkillMutationError

        learn = self._turn_learn.get()
        try:
            if learn is None or source != "cli":
                raise SkillMutationError("denied", "Criação não habilitada neste turno.")
            proposal, future = learn.propose(call)
        except SkillMutationError as error:
            result = _tool_error(call.id, str(error))
        else:
            self._creation_approvals[proposal.id] = learn
            try:
                yield InteractionEvent.tool_approval_request(proposal.id, call, conversation_id)
                decision = await self._await_approval(
                    proposal.id, future, call.name, conversation_id
                )
                if decision != "allow":
                    result = denied_tool_result(call)
                else:
                    result = await self._run_tool_with_hooks(
                        call, dispatch, conversation_id, source
                    )
            finally:
                self._creation_approvals.pop(proposal.id, None)
                learn.close()
        await self._observe_tool(call, result, conversation_id=conversation_id, source=source)
        await self._persist_tool_result(conversation_id, call, result, selection)
        yield InteractionEvent.from_tool_result(result, conversation_id)

    def skill_creation_proposal(self, *, approval_id: str, session_id: str):
        from kairos_skills.mutation_contract import SkillMutationError

        learn = self._creation_approvals.get(approval_id)
        if learn is None:
            raise SkillMutationError("denied", "Proposta expirada ou indisponível.")
        return learn.proposal(approval_id, session_id)

    def decide_skill_creation(self, *, approval_id: str, session_id: str, sha256: str, answer: str):
        self.skill_creation_proposal(approval_id=approval_id, session_id=session_id)
        self._creation_approvals[approval_id].decide(approval_id, session_id, sha256, answer)

    async def _run_tool_with_hooks(
        self,
        call: CanonicalToolCall,
        dispatch: Callable[..., Any],
        conversation_id: str,
        source: str,
    ) -> InteractionToolResult:
        """Executa a ferramenta avisando os plugins antes e depois.

        Só este caminho emite: recusa por aprovação, ferramenta não habilitada e
        limite de ferramentas não passam por aqui — a ferramenta **não rodou**, e
        um observador que fosse avisado assim registraria uma execução que não
        aconteceu.

        O payload leva a identidade da chamada e os argumentos, e **não** o corpo
        do resultado: ele é limitado a 32 KiB e já foi entregue ao modelo;
        copiá-lo para todo plugin registrado em toda chamada é imposto de latência
        para um dado que existe justamente no hook de transformação — que ainda
        não tem emissor.
        """
        await self._plugin_hook(
            "pre_tool_call",
            tool=call.name,
            arguments=call.arguments,
            conversation_id=conversation_id,
            source=source,
        )
        result = await execute_chat_tool(call, execute=dispatch)
        await self._plugin_hook(
            "post_tool_call",
            tool=call.name,
            is_error=result.is_error,
            conversation_id=conversation_id,
            source=source,
        )
        return result

    def _open_approval(self, conversation_id: str) -> tuple[str, asyncio.Future[str]]:
        approval_id = uuid.uuid4().hex
        future: asyncio.Future[str] = asyncio.get_running_loop().create_future()
        self._tool_approvals[approval_id] = (conversation_id, future)
        return approval_id, future

    async def _await_approval(
        self,
        approval_id: str,
        future: asyncio.Future[str],
        call_name: str,
        conversation_id: str,
    ) -> str:
        """Aguarda a decisão do usuário; timeout recusa por falha segura."""
        try:
            try:
                return await asyncio.wait_for(future, timeout=TOOL_APPROVAL_TIMEOUT_SECONDS)
            except TimeoutError:
                logger.warning(
                    "aprovação da ferramenta %r na conversa %s expirou; recusada",
                    call_name,
                    conversation_id,
                )
                return "deny"
        finally:
            self._tool_approvals.pop(approval_id, None)

    async def _observe_tool(
        self,
        call: CanonicalToolCall,
        result: InteractionToolResult,
        *,
        conversation_id: str,
        source: str,
    ) -> None:
        family = "search" if call.name == "web_search" else "tool"
        await self._observe(
            f"{family}.failed" if result.is_error else f"{family}.completed",
            meta={
                "origin": source,
                "call_type": "search" if call.name == "web_search" else "chat_tool",
                "status": "failed" if result.is_error else "completed",
                "tool": call.name,
                "conversation_id": conversation_id,
            },
        )

    def decide_tool_approval(
        self,
        *,
        approval_id: str,
        session_id: str,
        decision: str,
    ) -> None:
        """Resolve uma aprovação pendente do Chat; nunca bloqueia."""
        if decision not in {"allow", "deny"}:
            raise InteractionServiceError(
                "approval_invalid_decision",
                "decisão de aprovação inválida",
                retryable=False,
            )
        pending = self._tool_approvals.get(approval_id)
        if pending is None:
            raise InteractionServiceError(
                "approval_not_found",
                "aprovação não encontrada ou já expirada",
                retryable=False,
            )
        expected_session, future = pending
        if expected_session != session_id:
            raise InteractionServiceError(
                "approval_session_mismatch",
                "aprovação pertence a outra conversa",
                retryable=False,
            )
        if future.done():
            raise InteractionServiceError(
                "approval_already_decided",
                "aprovação já decidida",
                retryable=False,
            )
        future.set_result(decision)

    async def _stream_accountable_round(
        self,
        conversation_id: str,
        selection: ResolvedModelSelection,
        prepared: PreparedProviderAdapter | _LegacyPreparedAdapter,
        request: AdapterRequest,
        accumulator: TurnAccumulator,
        *,
        totals: TurnAccumulator,
        costs: list[InteractionCost],
        source: str,
        round_started: float,
        stream_payload: Mapping[str, Any] | None = None,
    ) -> AsyncIterator[InteractionEvent]:
        try:
            async with aclosing(
                self._stream_provider_round(
                    prepared,
                    request,
                    accumulator,
                    stream_payload=stream_payload or {},
                )
            ) as stream:
                async for event in stream:
                    yield event
        except BaseException as exc:
            event_code = (
                "chat.cancelled"
                if isinstance(exc, (asyncio.CancelledError, GeneratorExit))
                else "chat.failed"
            )
            outcome = await run_persistent_cleanup(
                lambda: self._record_interrupted_round(
                    conversation_id,
                    selection,
                    prepared,
                    accumulator,
                    totals=totals,
                    costs=costs,
                    event_code=event_code,
                    source=source,
                    round_started=round_started,
                ),
                task_name="kairos-interrupted-round-accounting",
            )
            if outcome.error is not None:
                logger.error("falha ao persistir contabilidade da chamada interrompida")
            raise

    async def _record_interrupted_round(
        self,
        conversation_id: str,
        selection: ResolvedModelSelection,
        prepared: PreparedProviderAdapter | _LegacyPreparedAdapter,
        accumulator: TurnAccumulator,
        *,
        totals: TurnAccumulator,
        costs: list[InteractionCost],
        event_code: str,
        source: str,
        round_started: float,
    ) -> None:
        if not accumulator.attempts:
            return
        cost = estimate_interaction_cost(
            prepared.price,
            accumulator.usage,
            accumulator.attempts,
            prepared.cost_source,
        )
        totals.add_attempt_usage(accumulator.usage)
        costs.append(cost)
        try:
            if not self._turn_ownership.is_lost():
                await self._persist_error(
                    conversation_id,
                    accumulator,
                    selection,
                    cost,
                    InteractionServiceError("cancelled", "Resposta interrompida.", retryable=False),
                    turn_accounting={
                        f"turn_{key}": value
                        for key, value in self._turn_display_metadata(
                            totals.usage, _combined_cost(costs)
                        ).items()
                    },
                )
        finally:
            await self._persist_provider_usage(
                conversation_id, selection, prepared, accumulator, cost
            )

        await self._observe_round(
            accumulator,
            event_code,
            meta=self._chat_event_meta(
                conversation_id=conversation_id,
                source=source,
                round_started=round_started,
                event_code=event_code,
            ),
        )

    async def _observe(self, code: str, *, meta: dict | None = None, **counters: int) -> None:
        if self._event_home is not None:
            await record_service_event_async(self._event_home, code, meta=meta, **counters)

    def _chat_event_meta(
        self,
        *,
        conversation_id: str,
        source: str,
        round_started: float,
        event_code: str,
        error_kind: str | None = None,
    ) -> dict:
        status = event_code.split(".", 1)[1] if "." in event_code else event_code
        meta: dict = {
            "origin": source,
            "call_type": "chat",
            "status": status,
            "duration_ms": max(0, round((time.monotonic() - round_started) * 1000)),
            "conversation_id": conversation_id,
        }
        if error_kind is not None:
            meta["error"] = error_kind
        return meta

    async def _observe_round(
        self, accumulator: TurnAccumulator, code: str, *, meta: dict | None = None
    ) -> None:
        counters = {"api_calls": accumulator.attempts}
        if accumulator.usage is not None:
            counters.update(
                input_tokens=accumulator.usage.input_tokens,
                output_tokens=accumulator.usage.output_tokens,
            )
        await self._observe(code, meta=meta, **counters)

    async def _stream_provider_round(
        self,
        prepared: PreparedProviderAdapter | _LegacyPreparedAdapter,
        request: AdapterRequest,
        accumulator: TurnAccumulator,
        *,
        stream_payload: Mapping[str, Any] | None = None,
    ) -> AsyncIterator[InteractionEvent]:
        base = dict(stream_payload or {})
        while True:
            if not await self._open_spending(prepared, request, accumulator, base):
                return
            accumulator.attempts += 1
            attempt = accumulator.attempts
            attempt_usage: TokenUsage | None = None
            failure: ProviderError | None = None
            try:
                provider_stream = prepared.create_adapter().stream(request)
                primary: BaseException | None = None
                try:
                    # D-PLUG.7: por tentativa de stream, que é a unidade que o
                    # observador enxerga — uma retentativa é outro stream, e
                    # `attempt` é o que separa as duas na telemetria.
                    self._observe_stream("on_stream_start", **base, attempt=attempt)
                    async for provider_event in provider_stream:
                        if provider_event.kind == "usage":
                            attempt_usage = provider_event.usage
                            continue
                        self._validate_tool_event(provider_event, accumulator)
                        accumulator.accept(provider_event)
                        self._observe_stream_delta(provider_event, base, attempt)
                        event = InteractionEvent.from_provider(provider_event)
                        if event is not None:
                            yield event
                except BaseException as exc:  # noqa: BLE001 - preserves primary unwind
                    primary = exc
                finally:
                    try:
                        await _finish_provider_stream(provider_stream, primary)
                    except BaseException as exc:
                        primary = exc
                        raise
                    finally:
                        self._observe_stream(
                            "on_stream_end",
                            **base,
                            attempt=attempt,
                            final_text=accumulator.text,
                            finished=primary is None,
                            error=None
                            if primary is None
                            else f"{type(primary).__name__}: {primary}",
                        )
            except ProviderError as exc:
                failure = exc
            finally:
                accumulator.add_attempt_usage(attempt_usage)
                self._close_spending(
                    attempt_usage, request, accumulator, refused=failure is not None
                )
            if failure is None or not await self._retries(failure, accumulator):
                return

    async def _retries(self, failure: ProviderError, accumulator: TurnAccumulator) -> bool:
        """Espera a vez da próxima tentativa, ou deixa a falha como resultado da rodada."""
        if self._retry_policy.can_retry(
            failure, accumulator
        ) and self._retry_policy.has_attempts_remaining(accumulator.attempts):
            await self._retry_policy.backoff(accumulator.attempts)
            return True
        accumulator.error = failure
        return False

    async def _open_spending(
        self,
        prepared: PreparedProviderAdapter | _LegacyPreparedAdapter,
        request: AdapterRequest,
        accumulator: TurnAccumulator,
        payload: Mapping[str, Any],
    ) -> bool:
        """Confere o teto antes de cada tentativa, porque cada uma pode ser cobrada."""
        if self._spending is None:
            return True
        try:
            accumulator.spending = await asyncio.to_thread(
                self._spending.open,
                request.model,
                prepared.price,
                prepared.billing.mode,
                str(payload.get("source", "")),
            )
        except InteractionServiceError as exc:
            accumulator.error = exc
            return False
        return True

    def _close_spending(
        self,
        usage: TokenUsage | None,
        request: AdapterRequest,
        accumulator: TurnAccumulator,
        *,
        refused: bool,
    ) -> None:
        """Síncrono de propósito: um turno cancelado também precisa fechar a chamada."""
        call, accumulator.spending = accumulator.spending, None
        if self._spending is None or call is None:
            return
        output = accumulator.text + accumulator.reasoning
        output += "".join(item.arguments for item in accumulator.tool_calls)
        self._spending.close(call, usage, request=request, output=output, refused=refused)

    @staticmethod
    def _validate_tool_event(event: ProviderEvent, accumulator: TurnAccumulator) -> None:
        if event.kind != "tool_call" or event.tool_call is None:
            return
        call = event.tool_call
        if (
            not isinstance(call.name, str)
            or not call.name.strip()
            or len(call.name) > 256
            or not isinstance(call.arguments, str)
            or not isinstance(call.id, str)
            or not call.id.strip()
            or len(call.id) > 256
            or any(previous.id == call.id for previous in accumulator.tool_calls)
            or len(accumulator.tool_calls) >= 32
        ):
            raise ProviderError(ProviderErrorKind.INCOMPATIBLE, retryable=False)

    async def _persist_tool_result(
        self,
        conversation_id: str,
        call: CanonicalToolCall,
        result: InteractionToolResult,
        selection: ResolvedModelSelection,
    ) -> None:
        args = (conversation_id, "tool", result.content, selection)
        kwargs = {
            "api_content": result.content,
            "tool_call_id": call.id,
            "tool_name": call.name,
            "display_metadata": {"is_error": result.is_error},
        }
        if self._persistence is not None:
            await self._persistence.append_turn_message(*args, **kwargs)
        else:
            self._messages.append_turn_message(*args, **kwargs)

    async def _repair_incomplete_tools(self, conversation_id: str) -> None:
        # Also repairs a process crash before accepting a new user message. Never
        # re-execute an unacknowledged tool: its external outcome is unknown.
        if self._turn_ownership.is_lost():
            return
        pending: dict[str, CanonicalToolCall] = {}
        for message in self._history(conversation_id):
            for call in message.tool_calls:
                pending[call.id] = call
            if message.role == "tool":
                pending.pop(message.tool_call_id, None)
        for call in pending.values():
            result = _tool_error(call.id, "ferramenta interrompida; resultado não disponível")
            args = (conversation_id, "tool")
            kwargs = {
                "content": result.content,
                "api_content": result.content,
                "tool_call_id": call.id,
                "tool_name": call.name,
                "display_metadata": json.dumps({"is_error": True}),
            }
            if self._persistence is not None:
                await self._persistence.append_message(*args, **kwargs)
            else:
                self._messages.append(*args, **kwargs)

    async def _prepare_turn(
        self,
        envelope: InteractionEnvelope,
        *,
        snapshot: InteractionSelectionSnapshot | None = None,
    ) -> tuple[
        InteractionSelectionSnapshot,
        PreparedProviderAdapter | _LegacyPreparedAdapter,
        ResolvedModelSelection,
        AdapterRequest,
    ]:
        if snapshot is None:
            snapshot = self._resolve_snapshot(envelope)
        if envelope.skills_catalog:
            self._require_catalog_model(snapshot.ref)
        if envelope.learn_request is not None:
            self._creation_tool()
            if not self._catalog_model_supports_tools(snapshot.ref):
                raise InteractionServiceError(
                    "learn", "/learn exige modelo com ferramentas confirmadas.", retryable=False
                )
        prepared = self._prepare(snapshot.ref)
        snapshot = replace(snapshot, credential_id=prepared.credential_id)
        selection = ResolvedModelSelection(ref=snapshot.ref, reason=snapshot.reason)
        initial_parameters = _thaw_parameters(snapshot.parameters)
        if self._persistence is not None:
            await self._persistence.initialize_selection(
                envelope.conversation_id,
                snapshot.ref,
                initial_parameters,
                profile=envelope.profile,
            )
        else:
            self._sessions.initialize_selection(
                envelope.conversation_id,
                snapshot.ref,
                initial_parameters,
                profile=envelope.profile,
            )
        if self._identity is not None:
            model = self._catalog_model(snapshot.ref)
            self._turn_identity.set(await asyncio.to_thread(self._identity, envelope, model))
        await self._persist_user(envelope, selection)
        return (
            snapshot,
            prepared,
            selection,
            AdapterRequest(
                model=snapshot.ref,
                messages=self._request_messages(envelope.conversation_id),
                parameters=snapshot.parameters,
                tools=self._chat_tools(envelope),
            ),
        )

    def _chat_tools(self, envelope: InteractionEnvelope) -> tuple[dict[str, Any], ...]:
        if envelope.learn_request is not None:
            return (self._creation_tool(),)
        catalog_tools = (self._catalog_tool(),) if envelope.skills_catalog else ()
        if envelope.tools:
            definitions = chat_tool_definitions(web_search_enabled=envelope.web_search)
            from kairos_tools.workspace import tool_allowed

            registered = registry.snapshot_registration()
            definitions = tuple(
                definition
                for definition in definitions
                if definition["function"]["name"] != "skill_view"
                if (
                    tool_allowed(
                        definition["function"]["name"],
                        override=(
                            registered.get(definition["function"]["name"]) is not None
                            and registered[definition["function"]["name"]].override_of is not None
                        ),
                    )
                    or (definition["function"]["name"] == "bash" and self._chat_sandbox is not None)
                )
            )
            return definitions + catalog_tools
        if envelope.web_search:
            return WEB_SEARCH_TOOLS + catalog_tools
        return catalog_tools

    def _catalog_model(self, ref: ProviderModelRef) -> CatalogModel | None:
        try:
            return self._resolver._catalog.find(ref)
        except UnknownModelError:
            return None

    def _catalog_model_supports_tools(self, ref: ProviderModelRef) -> bool:
        model = self._resolver._catalog.find(ref)
        return model.capabilities.tools is True

    def _require_catalog_model(self, ref: ProviderModelRef) -> None:
        self._catalog_tool()
        if not self._catalog_model_supports_tools(ref):
            raise InteractionServiceError(
                "skills_catalog",
                "Catálogo exige um modelo com suporte confirmado a ferramentas; selecione outro modelo.",
                retryable=False,
            )

    @staticmethod
    def _creation_tool() -> dict[str, Any]:
        import copy

        from kairos_tools.skill_create import SKILL_CREATE_DEFINITION, skill_create_tool

        entry = registry.snapshot_registration().get("skill_create")
        if entry is None or entry.handler is not skill_create_tool or entry.override_of is not None:
            raise InteractionServiceError(
                "learn", "Handler nativo de skill_create indisponível.", retryable=False
            )
        return copy.deepcopy(SKILL_CREATE_DEFINITION)

    @staticmethod
    def _catalog_tool() -> dict[str, Any]:
        import copy

        from kairos_tools.skill_view import SKILL_VIEW_DEFINITION, skill_view_tool

        entry = registry.snapshot_registration().get("skill_view")
        if entry is None or entry.handler is not skill_view_tool or entry.override_of is not None:
            raise InteractionServiceError(
                "skills_catalog",
                "Handler nativo de skill_view indisponível; remova o override.",
                retryable=False,
            )
        return copy.deepcopy(SKILL_VIEW_DEFINITION)

    def _catalog_notice(self, conversation_id: str) -> InteractionEvent | None:
        from kairos_integration.interaction_contract import SkillCatalogNotice

        catalog = self._turn_catalog.get()
        if catalog is None:
            if reason := self._turn_catalog_skip.get():
                return InteractionEvent(
                    kind="skill_catalog_skipped",
                    conversation_id=conversation_id,
                    catalog_skip_reason=reason,
                )
            return None
        fixed = catalog.snapshot
        return InteractionEvent(
            kind="skill_catalog_ready",
            conversation_id=conversation_id,
            catalog_notice=SkillCatalogNotice(
                fixed.digest, len(fixed.entries), fixed.omitted_skills, fixed.omitted_references
            ),
        )

    def _request_messages(self, conversation_id: str) -> tuple[CanonicalMessage, ...]:
        history = self._history(conversation_id)
        learn = self._turn_learn.get()
        if learn is not None:
            from kairos_skills.learn import build_learn_prompt

            for index in range(len(history) - 1, -1, -1):
                if history[index].role == "user":
                    current = replace(
                        history[index],
                        content=(
                            ContentPart(kind="text", value=build_learn_prompt(learn.request)),
                        ),
                    )
                    return (*history[:index], current, *history[index + 1 :])
            raise InteractionServiceError("learn", "Mensagem atual indisponível.", retryable=False)
        catalog = self._turn_catalog.get()
        # Uma única mensagem de sistema: nem todo provedor aceita duas.
        system = [
            text
            for text in (
                self._turn_identity.get(),
                catalog.snapshot.system_text if catalog is not None else None,
            )
            if text
        ]
        if not system:
            return history
        return (
            CanonicalMessage(
                role="system",
                content=(ContentPart(kind="text", value="\n\n".join(system)),),
            ),
            *history,
        )

    def _prepare(self, ref: ProviderModelRef) -> PreparedProviderAdapter | _LegacyPreparedAdapter:
        prepare = getattr(self._gateway, "prepare", None)
        if callable(prepare):
            return prepare(ref)
        return _LegacyPreparedAdapter(
            self._gateway,
            ref,
            billing_base_url=self._billing_base_url,
            billing_mode=self._billing_mode,
        )

    def _resolve_snapshot(self, envelope: InteractionEnvelope) -> InteractionSelectionSnapshot:
        context = self._context_loader.load(envelope)
        resolved = self._resolver.resolve(context)
        return InteractionSelectionSnapshot(
            ref=resolved.ref,
            reason=resolved.reason,
            parameters=_merged_parameters(context, message_parameters=envelope.parameters),
        )

    async def _ensure_session(self, envelope: InteractionEnvelope) -> None:
        if self._persistence is not None:
            await self._persistence.ensure(envelope.conversation_id, source=envelope.source)
            return
        self._sessions.ensure(envelope.conversation_id, source=envelope.source)

    async def _persist_user(
        self, envelope: InteractionEnvelope, selection: ResolvedModelSelection
    ) -> None:
        args = (envelope.conversation_id, "user", envelope.content, selection)
        kwargs = {"api_content": render_skill_context(envelope.content, envelope.skills)}
        if envelope.skills:
            kwargs["display_metadata"] = skill_display_metadata(envelope.skills)
        if self._persistence is not None:
            await self._persistence.append_turn_message(*args, **kwargs)
        else:
            self._messages.append_turn_message(*args, **kwargs)

    def _history(self, conversation_id: str) -> tuple[CanonicalMessage, ...]:
        return tuple(
            CanonicalMessage(
                role=row["role"],
                content=(ContentPart(kind="text", value=row["payload"]),),
                tool_call_id=row["tool_call_id"],
                tool_calls=self._rehydrate_tool_calls(row["tool_calls"]),
            )
            for row in self._messages.for_api(conversation_id)
        )

    async def _persist_assistant(
        self,
        conversation_id: str,
        accumulator: TurnAccumulator,
        selection: ResolvedModelSelection,
        cost: InteractionCost,
        *,
        turn_accounting: dict[str, object] | None = None,
    ) -> None:
        args = (conversation_id, "assistant", accumulator.text, selection)
        kwargs = {
            "api_content": accumulator.text,
            "finish_reason": accumulator.finish_reason,
            "reasoning": accumulator.reasoning or None,
            "tool_calls": self._tool_calls(accumulator.tool_calls),
            "display_metadata": self._turn_display_metadata(accumulator.usage, cost)
            | (turn_accounting or {}),
        }
        if self._persistence is not None:
            await self._persistence.append_turn_message(*args, **kwargs)
        else:
            self._messages.append_turn_message(*args, **kwargs)

    async def _persist_error(
        self,
        conversation_id: str,
        accumulator: TurnAccumulator,
        selection: ResolvedModelSelection,
        cost: InteractionCost,
        error: ProviderError | InteractionServiceError,
        *,
        turn_accounting: dict[str, object] | None = None,
    ) -> None:
        event = InteractionEvent.turn_error(error)
        metadata = self._turn_display_metadata(accumulator.usage, cost) | (turn_accounting or {})
        metadata.update(
            {
                "error": event.error,
                "error_kind": event.error_kind,
                "retryable": event.retryable,
            }
        )
        args = (conversation_id, "assistant", accumulator.text, selection)
        kwargs = {
            "api_content": accumulator.text,
            "finish_reason": "error",
            "reasoning": accumulator.reasoning or None,
            "tool_calls": self._tool_calls(accumulator.tool_calls),
            "display_kind": "error",
            "display_metadata": metadata,
        }
        if self._persistence is not None:
            await self._persistence.append_turn_message(*args, **kwargs)
        else:
            self._messages.append_turn_message(*args, **kwargs)

    async def _persist_provider_usage(
        self,
        conversation_id: str,
        selection: ResolvedModelSelection,
        prepared: PreparedProviderAdapter | _LegacyPreparedAdapter,
        accumulator: TurnAccumulator,
        cost: InteractionCost,
    ) -> None:
        if not accumulator.attempts:
            return
        self._usage.record_event(
            conversation_id,
            selection,
            billing_provider=prepared.billing.provider,
            billing_base_url=prepared.billing.base_url,
            billing_mode=prepared.billing.mode,
            usage=accumulator.usage,
            api_call_count=accumulator.attempts,
            estimated_cost_usd=cost.estimated_usd,
            actual_cost_usd=cost.actual_usd,
            cost_status=cost.status,
            cost_source=cost.source,
        )
        await self._flush_usage()

    async def _flush_usage(self) -> None:
        if self._persistence is not None:
            await self._persistence.flush_usage()
        else:
            self._usage.flush()

    async def _flush_terminal_usage(self) -> InteractionEvent | None:
        try:
            await self._flush_usage()
        except Exception:
            logger.exception("falha ao persistir contabilidade do turno")
            return InteractionEvent.turn_error(InteractionPersistenceError())
        return None

    @staticmethod
    def _tool_calls(tool_calls: list[CanonicalToolCall]) -> str | None:
        if not tool_calls:
            return None
        return json.dumps([asdict(tool_call) for tool_call in tool_calls], sort_keys=True)

    @staticmethod
    def _turn_display_metadata(
        usage: TokenUsage | None,
        cost: InteractionCost,
    ) -> dict[str, object]:
        return {
            "cost": {
                "estimated_usd": cost.estimated_usd,
                "actual_usd": cost.actual_usd,
                "status": cost.status,
                "source": cost.source,
            },
            "usage": (
                {
                    "input_tokens": usage.input_tokens,
                    "output_tokens": usage.output_tokens,
                    "cache_read_tokens": usage.cache_read_tokens,
                    "reasoning_tokens": usage.reasoning_tokens,
                    "cache_write_tokens": usage.cache_write_tokens,
                    "total_tokens": usage.total,
                }
                if usage is not None
                else None
            ),
        }

    @staticmethod
    def _rehydrate_tool_calls(raw: str | None) -> tuple[CanonicalToolCall, ...]:
        if not raw:
            return ()
        try:
            records = json.loads(raw)
        except json.JSONDecodeError:
            return ()
        if not isinstance(records, list):
            return ()
        calls = []
        for record in records:
            if not isinstance(record, dict):
                continue
            call_id = record.get("id")
            name = record.get("name")
            arguments = record.get("arguments", "")
            if (
                not isinstance(call_id, str)
                or not isinstance(name, str)
                or not isinstance(arguments, str)
            ):
                continue
            signature = record.get("thought_signature")
            calls.append(
                CanonicalToolCall(
                    id=call_id,
                    name=name,
                    arguments=arguments,
                    thought_signature=signature if isinstance(signature, str) else None,
                )
            )
        return tuple(calls)


def _tool_error(call_id: str, message: str) -> InteractionToolResult:
    return InteractionToolResult(call_id, json.dumps({"error": message}, ensure_ascii=False), True)


def _combined_cost(costs: list[InteractionCost]) -> InteractionCost:
    # Never present the known subset as the total when a round lacks pricing.
    if any(not _cost_is_present(cost) for cost in costs):
        return InteractionCost(status="unknown", source=costs[-1].source)
    total = sum(
        cost.actual_usd if cost.actual_usd is not None else cost.estimated_usd for cost in costs
    )
    # Uma rodada estimada torna o total uma estimativa: "informado" valeria só para parte dele.
    if any(cost.actual_usd is None for cost in costs):
        return InteractionCost(estimated_usd=total, status="estimated", source=costs[-1].source)
    return InteractionCost(actual_usd=total, status="actual", source=costs[-1].source)


def _error_kind(error: ProviderError | InteractionServiceError | None) -> str | None:
    if error is None:
        return None
    return error.kind.value if isinstance(error, ProviderError) else error.error_kind


def _merged_parameters(
    context: object,
    *,
    message_parameters: Mapping[str, object] | None = None,
) -> dict[str, object]:
    """Merge lower-precedence defaults first, preserving nested routing policy."""
    merged: dict[str, object] = {}
    for field_name in (
        "global_parameters",
        "profile_parameters",
        "activity_parameters",
        "conversation_parameters",
        "message_parameters",
    ):
        layer = getattr(context, field_name, None)
        if isinstance(layer, Mapping):
            _merge_mapping(merged, layer)
    if isinstance(message_parameters, Mapping):
        _merge_mapping(merged, message_parameters)
    return merged


def _cost_is_present(cost: InteractionCost) -> bool:
    return cost.estimated_usd is not None or cost.actual_usd is not None


def _thaw_parameters(value):
    if isinstance(value, Mapping):
        return {key: _thaw_parameters(item) for key, item in value.items()}
    if isinstance(value, (tuple, list)):
        return [_thaw_parameters(item) for item in value]
    return value


def _merge_mapping(target: dict[str, object], layer: Mapping[str, object]) -> None:
    for key, value in layer.items():
        current = target.get(key)
        if isinstance(current, dict) and isinstance(value, Mapping):
            _merge_mapping(current, value)
        elif isinstance(value, Mapping):
            nested: dict[str, object] = {}
            _merge_mapping(nested, value)
            target[key] = nested
        else:
            target[key] = value


class _LegacyPreparedAdapter:
    """Compatibility for injected gateways that predate the prepared boundary."""

    credential_id = None
    price = ModelPrice()
    cost_source = None
    pricing_version = None

    def __init__(
        self,
        gateway: object,
        ref: ProviderModelRef,
        *,
        billing_base_url: str = "",
        billing_mode: str = "unknown",
    ) -> None:
        self._gateway = gateway
        self._ref = ref
        self.billing = ProviderBillingMetadata(ref.provider, billing_base_url, billing_mode)

    def create_adapter(self) -> object:
        return self._gateway.create_adapter(self._ref)
