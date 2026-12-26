"""Composição do serviço de interação a partir de um único ``KAIROS_HOME``."""

from __future__ import annotations

import asyncio
import logging
import sqlite3
import threading
from collections.abc import AsyncIterator, Awaitable, Callable, Mapping
from contextlib import aclosing
from contextvars import ContextVar
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from kairos_integration.admission import InteractionAdmissionGate
from kairos_integration.chat_sandbox import ChatBashSandbox, parse_chat_sandbox_config
from kairos_integration.interaction_contract import InteractionEnvelope, InteractionEvent
from kairos_integration.interaction_service import InteractionService
from kairos_integration.persistence import SQLiteAsyncInteractionPersistence
from kairos_integration.router import InteractionRouter
from kairos_integration.selection_context import SelectionContextLoader
from kairos_integration.spending import SpendingGuard
from kairos_integration.turn_ownership import SQLiteAsyncTurnLeaseBackend
from kairos_providers import (
    CatalogModel,
    ModelSelectionContext,
    ModelSelectionResolver,
    ProviderModelRef,
)
from kairos_providers._async_cleanup import AsyncCleanupCoordinator, run_persistent_cleanup
from kairos_providers.composition import build_provider_gateway
from kairos_providers.gateway import CredentialSelectionRequiredError
from kairos_providers.selection import ModelSelectionUnavailableError
from kairos_providers.settings import load_config_document
from kairos_security.credentials import VaultError
from kairos_state import connect
from kairos_state.migrations import migrate
from kairos_state.repositories import MessageRepository, SessionRepository
from kairos_state.spending import SpendingStore

__all__ = [
    "ComposedInteractionService",
    "build_interaction_router",
    "build_interaction_service",
    "build_plugin_hooks",
]

logger = logging.getLogger(__name__)


@dataclass(frozen=True)
class _TurnComposition:
    gateway: Any
    resolver: ModelSelectionResolver
    context_loader: SelectionContextLoader


class _TurnScopedDependency:
    """Delegate to the immutable composition of the current turn."""

    def __init__(
        self,
        fallback: Any,
        current: ContextVar[_TurnComposition | None],
        name: str,
    ) -> None:
        self._fallback = fallback
        self._current = current
        self._name = name

    def __getattr__(self, name: str) -> Any:
        composition = self._current.get()
        dependency = self._fallback if composition is None else getattr(composition, self._name)
        return getattr(dependency, name)


def _load_config(home: Path) -> Mapping[str, Any]:
    return load_config_document(home)


def _run_async_cleanup(cleanup: Callable[[], Awaitable[None]]) -> None:
    """Executa cleanup async até o fim a partir de uma factory síncrona.

    O thread dedicado também funciona quando a factory é chamada dentro de um
    event loop já ativo; não agenda trabalho órfão nem bloqueia esse mesmo loop
    esperando uma coroutine que ele próprio teria de executar.
    """
    errors: list[BaseException] = []

    def runner() -> None:
        try:
            asyncio.run(cleanup())
        except BaseException as exc:  # noqa: BLE001 - preserva cancelamento do cleanup async
            errors.append(exc)

    thread = threading.Thread(target=runner, name="kairos-interaction-build-cleanup")
    thread.start()
    thread.join()
    if errors:
        raise errors[0]


class ComposedInteractionService(InteractionService):
    """Serviço cujos recursos foram criados pelo composition root."""

    def __init__(self, *, home: Path, connection: sqlite3.Connection, **kwargs: Any) -> None:
        admission = InteractionAdmissionGate()
        gateway = kwargs["gateway"]
        current: ContextVar[_TurnComposition | None] = ContextVar(
            f"kairos-interaction-turn-composition-{id(self)}", default=None
        )
        kwargs["gateway"] = _TurnScopedDependency(gateway, current, "gateway")
        kwargs["resolver"] = _TurnScopedDependency(kwargs["resolver"], current, "resolver")
        kwargs["context_loader"] = _TurnScopedDependency(
            kwargs["context_loader"], current, "context_loader"
        )
        super().__init__(admission=admission, event_home=home, **kwargs)
        self.home = home
        self.gateway = gateway
        self._turn_composition = current
        self._connection = connection
        self._chat_sandbox = kwargs.get("chat_sandbox")
        self._close = AsyncCleanupCoordinator(task_name="kairos-interaction-service-close")

    async def _stream_owned(self, envelope: InteractionEnvelope) -> AsyncIterator[InteractionEvent]:
        """Freeze fresh local configuration for one already-owned turn."""
        gateway = build_provider_gateway(self.home)
        primary: BaseException | None = None
        try:
            config = _load_config(self.home)
            profile_configs = config.get("profiles", {})
            if not isinstance(profile_configs, Mapping):
                profile_configs = {}
            composition = _TurnComposition(
                gateway=gateway,
                resolver=ModelSelectionResolver(gateway.catalog),
                context_loader=SelectionContextLoader(
                    self._sessions,
                    profile_configs=profile_configs,
                    global_config=config,
                ),
            )
            await self._refresh_missing_selection(composition, envelope)
            token = self._turn_composition.set(composition)
            try:
                async with aclosing(super()._stream_owned(envelope)) as stream:
                    async for event in stream:
                        yield event
            finally:
                self._turn_composition.reset(token)
        except (
            CredentialSelectionRequiredError,
            ModelSelectionUnavailableError,
            VaultError,
        ) as exc:
            primary = exc
            message, error_kind = _setup_failure(exc)
            yield InteractionEvent(
                kind="turn_error",
                conversation_id=envelope.conversation_id,
                error=message,
                error_kind=error_kind,
                retryable=False,
            )
        except BaseException as exc:
            primary = exc
            raise
        finally:
            if gateway is not self.gateway:
                outcome = await run_persistent_cleanup(
                    gateway.aclose,
                    task_name=f"kairos-interaction-turn-gateway-close:{envelope.conversation_id}",
                )
                if outcome.error is not None:
                    if isinstance(outcome.error, (KeyboardInterrupt, SystemExit)):
                        raise outcome.error
                    if primary is None:
                        raise outcome.error
                    logger.error(
                        "falha ao fechar gateway do turno; preservando desenrolamento primário",
                        exc_info=(
                            type(outcome.error),
                            outcome.error,
                            outcome.error.__traceback__,
                        ),
                    )
                if primary is None and outcome.cancellation is not None:
                    raise outcome.cancellation

    @staticmethod
    async def _refresh_missing_selection(
        composition: _TurnComposition,
        envelope: InteractionEnvelope,
    ) -> None:
        context = composition.context_loader.load(envelope)
        try:
            composition.resolver.resolve(context)
        except ModelSelectionUnavailableError:
            candidate = _first_selection_candidate(context)
            if candidate is None:
                raise
            await composition.gateway.refresh(candidate.provider)
            resolved = composition.resolver.resolve(context)
            if resolved.ref != candidate:
                raise ModelSelectionUnavailableError(
                    f"seleção indisponível: {candidate.provider}/{candidate.model}",
                    ref=candidate,
                ) from None

    async def aclose(self) -> None:
        """Fecha, uma única vez, somente os recursos criados por esta composição."""
        assert self._admission is not None
        await self._close.run(
            self._close_attempt,
            on_reserve=self._admission._start_draining,
        )

    async def _close_attempt(self) -> None:
        assert self._admission is not None
        await self._admission.drain()
        errors: list[BaseException] = []
        usage_flushed = False
        try:
            if self._persistence is not None:
                await self._persistence.aclose()
            else:
                self._usage.flush()
            usage_flushed = True
        except Exception as exc:  # noqa: BLE001 - agrega falha de persistência no shutdown
            errors.append(exc)
        try:
            await self.gateway.aclose()
        except BaseException as exc:  # noqa: BLE001 - tenta o banco mesmo sob cancelamento
            errors.append(exc)
        if self._chat_sandbox is not None:
            try:
                await self._chat_sandbox.aclose()
            except BaseException as exc:  # noqa: BLE001 - agrega falha de shutdown do sandbox
                errors.append(exc)
        if usage_flushed:
            try:
                self._connection.close()
            except Exception as exc:  # noqa: BLE001 - mantém as demais falhas de cleanup
                errors.append(exc)
        if errors:
            raise BaseExceptionGroup("falha ao fechar InteractionService", errors)
        await self._admission.mark_closed()

    async def __aenter__(self) -> ComposedInteractionService:
        return self

    async def __aexit__(self, exc_type: object, exc: object, traceback: object) -> None:
        await self.aclose()


def _setup_failure(exc: Exception) -> tuple[str, str]:
    """Texto público e categoria de um turno que não chegou ao modelo."""
    if isinstance(exc, ModelSelectionUnavailableError):
        # Nunca cai para outro modelo: a troca pode gerar cobrança e é decisão
        # de quem usa. O turno termina dizendo o que falta.
        return _unavailable_selection_message(exc), "model_unavailable"
    if isinstance(exc, CredentialSelectionRequiredError):
        return str(exc), "auth"
    return "Credencial ativa indisponível; verifique o cofre ou faça novo login.", "auth"


def _unavailable_selection_message(exc: ModelSelectionUnavailableError) -> str:
    if exc.ref is None:
        return "Nenhum modelo foi escolhido. Defina um modelo padrão antes de enviar."
    return (
        f"O modelo {exc.ref.provider}/{exc.ref.model} não está disponível no catálogo: "
        "o provedor pode tê-lo retirado ou o catálogo não pôde ser atualizado. "
        "Escolha outro modelo para continuar; nenhuma troca é feita automaticamente."
    )


def _identity_builder(
    home: Path,
) -> Callable[[InteractionEnvelope, CatalogModel | None], str]:
    from kairos_integration.identity import (
        AboutMe,
        AboutMeError,
        build_identity_text,
        load_about_me,
        personal_text,
    )

    def build(envelope: InteractionEnvelope, model: CatalogModel | None) -> str:
        try:
            about = load_about_me(home)
        except AboutMeError as error:
            # O texto pessoal é complemento: sem ele o turno segue, e a tela
            # Sobre mim mostra que o arquivo precisa de conserto.
            logger.warning("about_me_unavailable", extra={"reason": str(error)})
            about = AboutMe()
        return build_identity_text(
            now=datetime.now(UTC),
            personal=personal_text(about, source=envelope.source, model=model),
            time_zone=envelope.time_zone,
        )

    return build


def _first_selection_candidate(context: ModelSelectionContext) -> ProviderModelRef | None:
    for field in ("message", "conversation", "activity", "profile", "global_default"):
        candidate = getattr(context, field)
        if candidate is not None:
            return candidate
    return None


def build_interaction_service(home: Path) -> ComposedInteractionService:
    """Monta o grafo compartilhado de interação sem consultar estado global."""
    connection = connect(home / "state.db")
    gateway = None
    persistence = None
    chat_sandbox = None
    try:
        migrate(connection)
        gateway = build_provider_gateway(home)
        persistence = SQLiteAsyncInteractionPersistence(home / "state.db")
        sessions = SessionRepository(connection)
        config = _load_config(home)
        profile_configs = config.get("profiles", {})
        if not isinstance(profile_configs, Mapping):
            profile_configs = {}
        chat_sandbox = build_chat_sandbox(home, config)
        plugin_hooks, plugin_streams = build_plugin_hooks(home, config)
        return ComposedInteractionService(
            home=home,
            connection=connection,
            gateway=gateway,
            resolver=ModelSelectionResolver(gateway.catalog),
            context_loader=SelectionContextLoader(
                sessions,
                profile_configs=profile_configs,
                global_config=config,
            ),
            sessions=sessions,
            messages=MessageRepository(connection),
            usage=persistence.usage,
            persistence=persistence,
            skill_catalog_home=home,
            turn_leases=SQLiteAsyncTurnLeaseBackend(home / "state.db"),
            chat_sandbox=chat_sandbox,
            hooks=plugin_hooks,
            stream_hooks=plugin_streams,
            identity=_identity_builder(home),
            spending=SpendingGuard(SpendingStore(home)),
        )
    except BaseException as build_error:
        cleanup_errors: list[BaseException] = []
        if gateway is not None:
            try:
                _run_async_cleanup(gateway.aclose)
            except BaseException as exc:  # noqa: BLE001 - agrega cancelamento do cleanup async
                cleanup_errors.append(exc)
        if persistence is not None:
            try:
                _run_async_cleanup(persistence.aclose)
            except BaseException as exc:  # noqa: BLE001 - agrega cleanup do worker SQLite
                cleanup_errors.append(exc)
        if chat_sandbox is not None:
            try:
                _run_async_cleanup(chat_sandbox.aclose)
            except BaseException as exc:  # noqa: BLE001 - agrega cleanup do sandbox de chat
                cleanup_errors.append(exc)
        try:
            connection.close()
        except Exception as exc:  # noqa: BLE001 - agrega falha ao fechar SQLite
            cleanup_errors.append(exc)
        if cleanup_errors:
            raise BaseExceptionGroup(
                "falha ao compor e liberar InteractionService",
                [build_error, *cleanup_errors],
            ) from None
        raise


def build_chat_sandbox(home: Path, config: Mapping[str, Any]) -> ChatBashSandbox | None:
    """Abre a sandbox do turno comum somente por opt-in fail-closed.

    `chat.sandboxed_bash: true` em config.yaml. Config malformada (seção `chat`
    não-mapeamento ou flag não-booleana) levanta `ValueError` — nunca cala para
    o default; `code_execution.*` malformado também levanta por
    `load_execution_limits`.
    """
    chat_section = config.get("chat")
    if chat_section is None:
        return None
    if not isinstance(chat_section, Mapping):
        raise ValueError("chat deve ser um mapeamento em config.yaml")
    if not parse_chat_sandbox_config(chat_section.get("sandboxed_bash")):
        return None
    return ChatBashSandbox(home)


def build_plugin_hooks(home: Path, config: Mapping[str, Any]):
    """Lê os plugins instalados e devolve emissor e despachante de stream.

    São **dois** objetos porque o modo de despacho é diferente (D-PLUG.7): o
    emissor espera o callback (`await`), o despachante da família stream
    enfileira sem `await` para não segurar o token. Saem do mesmo registro, e
    ambos são `None` quando não há plugin nenhum.

    `plugins.disabled` no `config.yaml` desliga um plugin sem desinstalá-lo, que é
    o caminho para um plugin quebrado sair do caminho do turno sem apagar o
    diretório. Parse **fail-closed**: seção `plugins` que não seja mapeamento, ou
    `disabled` que não seja lista de nomes, levanta `ValueError` — um
    interruptor malformado que cala para "ninguém desabilitado" seria o pior
    desfecho possível, porque o usuário acredita que desligou.

    Sem `<home>/plugins`, nada é lido, nada é importado e o retorno é
    `(None, None)`: uma instalação sem plugins não paga nada por ter emitter no
    caminho do turno.
    """
    from kairos_plugins.emitter import HookEmitter
    from kairos_plugins.loader import disabled_from_config, load_plugins
    from kairos_plugins.stream_dispatcher import StreamHookDispatcher

    # O gate de config roda antes de qualquer leitura do disco: um
    # `plugins.disabled` malformado levanta mesmo sem plugin nenhum instalado.
    disabled = disabled_from_config(config)
    loaded = load_plugins(home, disabled=disabled)
    if loaded.empty:
        return None, None
    return HookEmitter(loaded.registry), StreamHookDispatcher(loaded.registry)


def build_interaction_router(home: Path) -> InteractionRouter:
    """Compose model execution with an explicit client for the shared runtime host."""
    from kairos_runtime import RuntimeClient

    canonical_home = Path(home).expanduser().resolve()
    model_service = build_interaction_service(canonical_home)
    return InteractionRouter(
        canonical_home,
        model_service,
        RuntimeClient(canonical_home / "run" / "runtime.sock"),
    )
