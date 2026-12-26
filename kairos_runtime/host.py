"""Host Unix local que possui o serviço e o subprocesso Codex compartilhados."""

from __future__ import annotations

import asyncio
import errno
import fcntl
import logging
import os
import socket
import stat
from contextlib import asynccontextmanager
from dataclasses import dataclass, replace
from pathlib import Path
from typing import Any

import yaml

from kairos_container import CONTAINER_MODE_FILENAME
from kairos_filesystem.config import read_config_text

from .auth import RuntimeAuth
from .codex_adapter import CodexAppServerAdapter
from .errors import RuntimeErrorInfo
from .projects import discover_projects
from .redaction import public_error
from .service import AgentRuntimeService
from .store import RuntimeStore
from .supervisor import CodexSupervisor
from .wire import MAX_MESSAGE_BYTES, encode_message, read_message, runtime_event_to_json

__all__ = ["serve_runtime"]

_METHODS = frozenset(
    {
        "session.create",
        "session.create_project",
        "assistant.projects",
        "assistant.revisions",
        "session.get",
        "session.changes",
        "session.end",
        "turn.submit",
        "turn.cancel",
        "events.subscribe",
        "approval.decide",
        "runtime.status",
        "account.status",
        "account.usage",
        "account.login",
        "account.cancel",
        "account.logout",
        "audit.collect",
    }
)

_SAFE_DETAILED_ERRORS = frozenset({("invalid_event", "mensagem de runtime excede o limite", False)})
_ASSISTANT_READER_LIMIT = 4

# An uncertain cleanup must keep both the original flock and the supervisor
# object reachable. Process supervision can then fail closed instead of
# silently allowing a second host beside a possibly-live child.
_RETAINED_CLEANUPS: list[tuple[int, object, object]] = []


@dataclass(frozen=True)
class _Config:
    enabled: bool
    executable: str
    allowed_directories: tuple[str, ...]
    broad_enabled: bool
    backend: str = "local"
    docker_image: str = "kairos:external-sandbox"
    model: str = "gpt-5.5"
    max_workers: int = 2
    project_catalogs: tuple[str, ...] = ()
    project_versions: tuple[dict, ...] = ()


def _socket_session(details: dict) -> dict:
    """Sessão vinculada sai do socket sem o caminho local da exportação.

    A leitura pelo socket confia no UID; o caminho fica no broker e o projeto
    é identificado por `project_id` e `project_revision`.
    """
    if details.get("project_id") is None:
        return details
    return {**details, "requested_cwd": None, "canonical_cwd": None}


class MutationFence:
    """Cerca de mutações do broker, com leitores e um escritor.

    Operações de sessão e turno entram em modo compartilhado: a ordem entre
    elas é do serviço (`_lock(session_id)`), e uma delas esperando a trava da
    autoridade de projeto não para as demais. Conta e recuperação do processo
    filho entram em modo exclusivo, com preferência sobre novos leitores;
    `account.status`, que só lê a conta, entra compartilhado.

    Ordem de travas: cerca → sessão → autoridade (com prazo) → transação do
    `state.db`. Nenhum caminho pega a autoridade e depois a sessão.

    Os contadores mudam sem `await` entre a checagem e a atualização, e a
    liberação é síncrona: um cancelamento na saída não deixa leitor nem
    escritor presos. Um escritor que desiste da espera devolve a vez aos
    leitores bloqueados pela preferência dele.
    """

    def __init__(self) -> None:
        self._readers = 0
        self._writer = False
        self._writers_waiting = 0
        self._signal = asyncio.Event()

    def _notify(self) -> None:
        # Acorda todos os que esperam a mudança atual; cada um volta a checar.
        signal, self._signal = self._signal, asyncio.Event()
        signal.set()

    async def _changed(self) -> None:
        await self._signal.wait()

    @asynccontextmanager
    async def shared(self):
        while self._writer or self._writers_waiting:
            await self._changed()
        self._readers += 1
        try:
            yield
        finally:
            self._readers -= 1
            self._notify()

    @asynccontextmanager
    async def exclusive(self):
        self._writers_waiting += 1
        try:
            while self._writer or self._readers:
                await self._changed()
        except BaseException:
            self._writers_waiting -= 1
            self._notify()
            raise
        self._writers_waiting -= 1
        self._writer = True
        try:
            yield
        finally:
            self._writer = False
            self._notify()


class _Host:
    def __init__(
        self,
        *,
        config: _Config | None,
        service=None,
        supervisor=None,
        auth=None,
        startup_error=None,
        project_authority=None,
        audit=None,
    ) -> None:
        self.config = config
        self.service = service
        self.supervisor = supervisor
        self.auth = auth
        self.startup_error = startup_error
        self.project_authority = project_authority
        #: Ponte do monitor de auditoria (E1.7-impl); ``None`` sem autoridade/âncora.
        self.audit = audit
        self.accepting = True
        self.running = True
        self.mutations = MutationFence()
        self._assistant_slots = asyncio.Semaphore(_ASSISTANT_READER_LIMIT)

    async def handle(self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        try:
            self._check_peer(writer)
            request = await read_message(reader)
            request_id = request.get("id")
            method = request.get("method")
            params = request.get("params")
            if (
                not isinstance(request_id, str)
                or not request_id
                or method not in _METHODS
                or not isinstance(params, dict)
            ):
                raise RuntimeErrorInfo("invalid_event", "requisição de runtime inválida", False)
            if method == "events.subscribe":
                await self._subscribe(params, reader, writer)
                return
            if method == "audit.collect":
                result = await self._dispatch_audit(params)
            else:
                result = await self._dispatch(method, params)
            writer.write(encode_message({"id": request_id, "result": result}))
            await writer.drain()
        except asyncio.CancelledError:
            raise
        except Exception as exc:  # noqa: BLE001 - public IPC error boundary
            error = _public_error(exc)
            request_id = locals().get("request_id")
            try:
                writer.write(
                    encode_message(
                        {
                            "id": request_id if isinstance(request_id, str) else "invalid",
                            "error": {
                                "code": error.code,
                                "message": error.message,
                                "retryable": error.retryable,
                            },
                        }
                    )
                )
                await writer.drain()
            except (ConnectionError, OSError):
                pass
        finally:
            writer.close()
            try:
                await writer.wait_closed()
            except (ConnectionError, OSError):
                pass

    async def _dispatch(self, method: str, params: dict[str, Any]) -> Any:
        if method == "runtime.status":
            return self._runtime_status()
        if method.startswith("account."):
            return await self._dispatch_account(method, params)
        if method.startswith("assistant."):
            if self._assistant_slots.locked():
                raise RuntimeErrorInfo("unavailable", "autoridade de projeto indisponível", True)
            async with self._assistant_slots:
                return await asyncio.to_thread(self._dispatch_assistant, method, params)
        # Fail immediately while recovery owns the mutation fence, then verify
        # readiness again after acquiring it to close the child-exit race.
        self._available_service()
        async with self.mutations.shared():
            service = self._available_service()
            if method == "session.create":
                return await service.create(
                    **_exact(
                        params,
                        {"cwd", "sandbox"},
                        {"consent", "source", "parent_session_id", "session_id"},
                    )
                )
            if method == "session.get":
                return _socket_session(await service.get(**_exact(params, {"session_id"})))
            if method == "session.create_project":
                return _socket_session(
                    await service.create_project(
                        **_exact(params, {"project_id", "revision"}, {"session_id"})
                    )
                )
            if method == "session.changes":
                return await service.changes(**_exact(params, {"session_id"}))
            if method == "session.end":
                await service.end(**_exact(params, {"session_id"}))
                return None
            if method == "turn.submit":
                return await service.submit(
                    **_exact(params, {"session_id", "content", "idempotency_key"})
                )
            if method == "turn.cancel":
                await service.cancel(**_exact(params, {"session_id", "turn_id"}))
                return None
            if method == "approval.decide":
                await service.decide(**_exact(params, {"session_id", "approval_id", "decision"}))
                return None
        raise RuntimeErrorInfo("invalid_event", "requisição de runtime inválida", False)

    def _runtime_status(self) -> dict:
        if self.config is not None and not self.config.enabled:
            return {
                "enabled": False,
                "state": "disabled",
                "authorized_projects": [],
                "project_versions": [],
                "sandbox_profiles": [],
            }
        choices = {
            "project_versions": list(self.config.project_versions) if self.config else [],
            "authorized_projects": list(self.config.allowed_directories)
            if self.config is not None
            else [],
            "sandbox_profiles": [
                "read_only",
                "workspace_write",
                *(
                    ["broad_access"]
                    if self.config is not None and self.config.broad_enabled
                    else []
                ),
            ]
            if self.config is not None
            else [],
        }
        if not self._runtime_ready():
            return {"enabled": True, "state": "unavailable", **choices}
        return {"enabled": True, "state": "ready", **choices}

    def _dispatch_assistant(self, method: str, params: dict[str, Any]):
        from kairos_tools.authorization import WEB_PROJECT_OPERATOR

        authority = self.project_authority
        if authority is None:
            raise RuntimeErrorInfo("unavailable", "autoridade de projeto indisponível", False)
        if method == "assistant.projects":
            values = _exact(params, set(), {"project_id"})
            project = values.get("project_id")
            if project is None or isinstance(project, str):
                return authority.assistant_projects(WEB_PROJECT_OPERATOR, project)
        else:
            project = _exact(params, {"project_id"})["project_id"]
            if isinstance(project, str):
                if authority.assistant_projects(WEB_PROJECT_OPERATOR, project):
                    revisions = authority.runtime_projects(WEB_PROJECT_OPERATOR, project)
                    if authority.assistant_projects(WEB_PROJECT_OPERATOR, project):
                        return revisions
                raise RuntimeErrorInfo("project_not_found", "projeto indisponível", False)
        raise RuntimeErrorInfo("invalid_event", "projeto de runtime inválido", False)

    async def _dispatch_audit(self, params: dict[str, Any]) -> dict:
        """Coleta de auditoria pedida pelo tick do processo Web (E1.7-impl).

        A admissão (resolver o grant com prazo e disparar a coleta) entra na
        cerca compartilhada, como as operações de sessão; a coleta longa roda
        fora dela, e a espera pelo desfecho também. Não depende do Codex: a
        auditoria só usa a autoridade e o ``AuditService`` do broker.
        """
        bridge = self.audit
        if bridge is None:
            return {"outcome": "failure", "code": "audit_unavailable", "run_id": None}
        try:
            async with self.mutations.shared():
                immediate = await bridge.admit(params)
        except ValueError:
            raise RuntimeErrorInfo(
                "invalid_event", "requisição de runtime inválida", False
            ) from None
        if immediate is not None:
            return immediate
        return await bridge.outcome(params["idempotency_key"])

    async def _dispatch_account(self, method: str, params: dict[str, Any]) -> Any:
        self._available_service()
        if method == "account.status":
            # Só lê a conta: compartilha a cerca e não espera operações de
            # sessão em curso. Troca de conta e recuperação seguem exclusivas.
            async with self.mutations.shared():
                self._available_service()
                return await self._available_auth().status(**_exact(params, set()))
        if method == "account.usage":
            async with self.mutations.shared():
                self._available_service()
                return await self._available_auth().usage(**_exact(params, set()))
        async with self.mutations.exclusive():
            service = self._available_service()
            auth = self._available_auth()
            if method == "account.login":
                if self.config is not None and getattr(self.config, "backend", "local") == "docker":
                    await service.ensure_account_idle()
                return await auth.login(**_exact(params, {"mode"}, {"api_key"}))
            if method == "account.cancel":
                await auth.cancel(**_exact(params, {"login_id"}))
                return None
            if method == "account.logout":
                _exact(params, set())
                await service.ensure_account_idle()
                await auth.logout()
                return None
        raise RuntimeErrorInfo("invalid_event", "requisição de runtime inválida", False)

    async def _subscribe(
        self,
        params: dict[str, Any],
        reader: asyncio.StreamReader,
        writer: asyncio.StreamWriter,
    ) -> None:
        service = self._available_service()
        values = _exact(params, {"session_id"}, {"cursor"})
        subscription = service.subscribe(**values)

        async def forward_events() -> None:
            async for event in subscription:
                writer.write(encode_message({"event": runtime_event_to_json(event)}))
                await writer.drain()

        forward = asyncio.create_task(forward_events(), name="runtime-subscription-forward")
        disconnected = asyncio.create_task(reader.read(1), name="runtime-subscription-eof")
        try:
            done, _pending = await asyncio.wait(
                {forward, disconnected}, return_when=asyncio.FIRST_COMPLETED
            )
            if forward in done:
                await forward
        finally:
            for task in (forward, disconnected):
                if not task.done():
                    task.cancel()
            await asyncio.gather(forward, disconnected, return_exceptions=True)
            close = getattr(subscription, "aclose", None)
            if close is not None:
                await close()

    def _available_service(self):
        if not self._runtime_ready():
            raise RuntimeErrorInfo("unavailable", "host de runtime indisponível", True)
        return self.service

    def _available_auth(self):
        if self.auth is None:
            raise RuntimeErrorInfo("unavailable", "operações de conta indisponíveis", False)
        return self.auth

    def _runtime_ready(self) -> bool:
        if not self.accepting or self.service is None:
            return False
        runtime = getattr(self.service, "runtime", None)
        if runtime is not None and not getattr(runtime, "ready", True):
            return False
        if self.supervisor is None:
            return True
        process = self.supervisor.process
        return process is not None and process.returncode is None

    @staticmethod
    def _check_peer(writer: asyncio.StreamWriter) -> None:
        if not hasattr(socket, "SO_PEERCRED"):
            return
        peer = writer.get_extra_info("socket")
        if peer is None:
            raise RuntimeErrorInfo("unavailable", "peer de runtime inválido", False)
        credentials = peer.getsockopt(socket.SOL_SOCKET, socket.SO_PEERCRED, 12)
        uid = int.from_bytes(credentials[4:8], byteorder="little", signed=True)
        if uid != os.getuid():
            raise RuntimeErrorInfo("unavailable", "peer de runtime inválido", False)


async def serve_runtime(home: Path) -> None:  # noqa: PLR0912, PLR0915
    """Own one canonical-home host until cancellation; never autostarted by clients."""
    canonical_home = _canonical_home(home)
    run_dir = _secure_directory(canonical_home / "run")
    lock_fd = _acquire_lock(run_dir / "runtime.lock")
    socket_path = run_dir / "runtime.sock"
    try:
        _remove_stale_socket(socket_path)
    except BaseException:
        os.close(lock_fd)
        raise
    supervisor = None
    service = None
    auth = None
    server = None
    monitor = None
    config = None
    project_authority = None
    startup_error = None
    startup_phase = "configuration"
    docker_resources = []
    try:
        try:
            config = _load_config(canonical_home)
            from kairos_tools.authorization import configured_project_authority

            project_authority = configured_project_authority()
            if config.enabled:
                config = await _discover_config(config)
            startup_phase = "runtime"
            if config.enabled:
                codex_home = _secure_directory(canonical_home / "codex-runtime")
                inherited_fd = os.dup(lock_fd)
                try:
                    options = {}
                    if config.backend == "docker":
                        options = {
                            "server_args": (
                                "-c",
                                'cli_auth_credentials_store="file"',
                                "app-server",
                                "--listen",
                                "stdio://",
                            ),
                            "subprocess_exec": _auth_subprocess,
                        }
                    supervisor = CodexSupervisor(
                        codex_home=str(codex_home),
                        executable=config.executable,
                        lock_fds=(inherited_fd,),
                        **options,
                    )
                except BaseException:
                    os.close(inherited_fd)
                    raise
                if (
                    config.backend == "local"
                    and (canonical_home / CONTAINER_MODE_FILENAME).is_file()
                ):
                    startup_phase = "sandbox"
                    await supervisor.probe_sandbox()
                    startup_phase = "runtime"
                await supervisor.start()
                if config.backend == "docker":
                    from .docker_backend.auth import ChatGPTAuth, ChatGPTModelTransport
                    from .docker_backend.registry import SessionRegistry
                    from .docker_backend.runtime import DockerSessionRuntime

                    auth = ChatGPTAuth(supervisor.rpc, codex_home)
                    registry = SessionRegistry(canonical_home / "docker-sessions")
                    docker_resources.append(registry)
                    transport = ChatGPTModelTransport(auth, model=config.model)
                    docker_resources.insert(0, transport)
                    runtime = DockerSessionRuntime(
                        registry,
                        image=config.docker_image,
                        transport=transport,
                        model=config.model,
                        max_workers=config.max_workers,
                    )
                    docker_resources.insert(0, runtime)
                    await runtime.recover()
                else:
                    runtime = CodexAppServerAdapter(supervisor)
                    auth = RuntimeAuth(supervisor.rpc)
                service = AgentRuntimeService(
                    RuntimeStore(canonical_home / "state.db"),
                    runtime,
                    allowed_directories=config.allowed_directories,
                    broad_enabled=config.broad_enabled,
                    inactivity_confirmed=lambda generation: _attests_inactive(
                        lock_fd, runtime, generation
                    ),
                    project_authority=project_authority if config.backend == "docker" else None,
                )
                await service.recover()
        except Exception as exc:  # noqa: BLE001 - status evita restart loop
            startup_error = _public_error(exc)
            # One fixed diagnosis per failed startup; never interpolate exception data.
            if isinstance(exc, RuntimeErrorInfo) and exc.code == "incompatible":
                diagnosis = "versão ou protocolo do runtime incompatível"
            elif startup_phase == "configuration":
                diagnosis = "configuração de runtime inválida"
            elif startup_phase == "sandbox":
                diagnosis = "sandbox do runtime indisponível"
            else:
                diagnosis = "runtime indisponível durante inicialização"
            logging.getLogger(__name__).error("Agent Runtime: %s", diagnosis)
            await _close_host_resources(auth, service, supervisor, docker_resources)
            auth = service = supervisor = None
            docker_resources.clear()
        from kairos_cron.audit_bridge import AuditBridge

        host = _Host(
            config=config,
            service=service,
            supervisor=supervisor,
            auth=auth,
            startup_error=startup_error,
            project_authority=project_authority,
            # Autoridade, âncora e `state.db` existem só aqui (desenho da E2).
            audit=AuditBridge.configured(canonical_home),
        )
        if service is not None and supervisor is not None:
            monitor_function = _monitor_docker if config.backend == "docker" else _monitor_runtime
            monitor = asyncio.create_task(
                monitor_function(host, supervisor, service), name="runtime-host-monitor"
            )
        server = await asyncio.start_unix_server(
            host.handle, path=str(socket_path), limit=MAX_MESSAGE_BYTES + 2
        )
        os.chmod(socket_path, 0o600, follow_symlinks=False)
        async with server:
            await server.serve_forever()
    finally:
        if server is not None:
            server.close()
            await server.wait_closed()
        if "host" in locals():
            host.running = False
            host.accepting = False
        if monitor is not None:
            monitor.cancel()
            await asyncio.gather(monitor, return_exceptions=True)
        close_error = None
        try:
            await _close_host_resources(auth, service, supervisor, docker_resources)
        except BaseException as exc:  # noqa: BLE001 - ownership incerta deve ficar retida
            close_error = exc
        if close_error is None:
            _unlink_owned_socket(socket_path)
            os.close(lock_fd)
        if close_error is not None:
            _RETAINED_CLEANUPS.append((lock_fd, service, (supervisor, docker_resources)))
            raise close_error


async def _close_host_resources(auth, service, supervisor, docker_resources):
    errors = []
    asynchronous = [service, auth]
    if service is None or docker_resources:
        asynchronous.append(supervisor)
    asynchronous.extend(resource for resource in docker_resources if hasattr(resource, "aclose"))
    for resource in asynchronous:
        if resource is not None:
            try:
                await resource.aclose()
            except BaseException as exc:  # noqa: BLE001 - attempt every owned process
                errors.append(exc)
    if errors:
        # Keep the registry descriptors available for retry of uncertain removal.
        raise errors[0]
    for resource in docker_resources:
        if not hasattr(resource, "aclose"):
            resource.close()


async def _auth_subprocess(*args, env, **kwargs):
    """Auth-only Codex runs outside project configuration and personal profiles."""
    home = env["CODEX_HOME"]
    return await asyncio.create_subprocess_exec(
        *args,
        **kwargs,
        cwd=home,
        env={
            "PATH": os.environ.get("PATH", os.defpath),
            "LANG": "C.UTF-8",
            "HOME": home,
            "CODEX_HOME": home,
        },
    )


async def _monitor_docker(host, supervisor, service):
    """An auth broker crash closes admission; restart performs durable worker recovery."""
    process = supervisor.process
    if process is not None:
        await process.wait()
    if host.running:
        host.accepting = False
        async with host.mutations.exclusive():
            await service.pause_runtime(service.runtime.generation)
            await service.runtime.aclose()


def _canonical_home(home: Path) -> Path:
    path = Path(home).expanduser()
    path.mkdir(parents=True, exist_ok=True)
    return path.resolve(strict=True)


async def _monitor_runtime(host: _Host, supervisor, service) -> None:
    """Restart a dead child and finish durable recovery before reopening admission."""
    while host.running:
        process = supervisor.process
        if process is None:
            host.accepting = False
            return
        generation = supervisor.generation
        await process.wait()
        if not host.running:
            return
        host.accepting = False
        try:
            async with host.mutations.exclusive():
                await service.pause_runtime(generation)
                await supervisor.restart()
                if host.auth is not None:
                    await host.auth.replace_rpc(supervisor.rpc)
                await service.recover()
                service.resume_runtime()
        except asyncio.CancelledError:
            raise
        except Exception:  # noqa: BLE001 - status remains safely unavailable
            return
        if host.running:
            host.accepting = True


def _secure_directory(path: Path) -> Path:
    try:
        path.mkdir(mode=0o700)
    except FileExistsError:
        pass
    info = path.lstat()
    if not stat.S_ISDIR(info.st_mode) or info.st_uid != os.getuid():
        raise RuntimeErrorInfo("invalid_directory", "diretório de runtime inseguro", False)
    os.chmod(path, 0o700, follow_symlinks=False)
    return path


def _acquire_lock(path: Path) -> int:
    flags = os.O_CREAT | os.O_RDWR
    if hasattr(os, "O_NOFOLLOW"):
        flags |= os.O_NOFOLLOW
    try:
        fd = os.open(path, flags, 0o600)
    except OSError as exc:
        raise RuntimeErrorInfo("unavailable", "host de runtime já está ativo", True) from exc
    try:
        info = os.fstat(fd)
        if not stat.S_ISREG(info.st_mode) or info.st_uid != os.getuid():
            raise RuntimeErrorInfo("invalid_directory", "lock de runtime inseguro", False)
        os.fchmod(fd, 0o600)
        fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except OSError as exc:
        os.close(fd)
        if exc.errno in {errno.EACCES, errno.EAGAIN}:
            raise RuntimeErrorInfo("unavailable", "host de runtime já está ativo", True) from exc
        raise RuntimeErrorInfo("invalid_directory", "lock de runtime inseguro", False) from exc
    except BaseException:
        os.close(fd)
        raise
    return fd


def _remove_stale_socket(path: Path) -> None:
    try:
        info = path.lstat()
    except FileNotFoundError:
        return
    if not stat.S_ISSOCK(info.st_mode) or info.st_uid != os.getuid():
        raise RuntimeErrorInfo("invalid_directory", "socket de runtime inseguro", False)
    path.unlink()


def _unlink_owned_socket(path: Path) -> None:
    try:
        info = path.lstat()
    except FileNotFoundError:
        return
    if stat.S_ISSOCK(info.st_mode) and info.st_uid == os.getuid():
        path.unlink()


def _load_config(home: Path) -> _Config:
    try:
        text = read_config_text(home)
        raw = yaml.safe_load(text) if text is not None else {}
    except (ValueError, yaml.YAMLError):
        raise RuntimeErrorInfo(
            "invalid_policy", "configuração de runtime inválida", False
        ) from None
    if raw is None:
        raw = {}
    if not isinstance(raw, dict):
        raise RuntimeErrorInfo("invalid_policy", "configuração de runtime inválida", False)
    section = raw.get("agent_runtime", {})
    if not isinstance(section, dict):
        raise RuntimeErrorInfo("invalid_policy", "configuração de runtime inválida", False)
    enabled = section.get("enabled", False)
    broad = section.get("broad_access_enabled", False)
    binary = section.get("codex_binary", "codex")
    roots = section.get("allowed_directories", [])
    catalogs = section.get("project_catalogs", [])
    backend = section.get("backend", "local")
    image = section.get("docker_image", "kairos:external-sandbox")
    model = section.get("model", "gpt-5.5")
    max_workers = section.get("max_workers", 2)
    if (
        type(enabled) is not bool
        or type(broad) is not bool
        or not isinstance(binary, str)
        or not binary.strip()
        or not isinstance(roots, list)
        or any(not isinstance(root, str) or not root.strip() for root in roots)
        or not isinstance(catalogs, list)
        or any(
            not isinstance(path, str)
            or not path.strip()
            or "\x00" in path
            or not Path(path).is_absolute()
            or str(Path(path)) != path
            or ".." in Path(path).parts
            for path in catalogs
        )
        or backend not in ("local", "docker")
        or not isinstance(image, str)
        or not image
        or image.startswith("-")
        or not isinstance(model, str)
        or not model.strip()
        or type(max_workers) is not int
        or not 1 <= max_workers <= 64
        or (backend == "docker" and broad)
    ):
        raise RuntimeErrorInfo("invalid_policy", "configuração de runtime inválida", False)
    if backend == "docker":
        broker = home.resolve()
        for root in [*roots, *catalogs]:
            project = Path(root).expanduser().resolve()
            if project.is_relative_to(broker) or broker.is_relative_to(project):
                raise RuntimeErrorInfo(
                    "invalid_policy", "projeto sobrepõe diretório privado do broker", False
                )
    return _Config(
        enabled, binary, tuple(roots), broad, backend, image, model, max_workers, tuple(catalogs)
    )


async def _discover_config(config: _Config) -> _Config:
    """Hash catalogs once at broker startup, never during healthcheck config reads."""
    versions = await asyncio.to_thread(discover_projects, config.project_catalogs)
    roots = tuple(dict.fromkeys((*config.allowed_directories, *(v["cwd"] for v in versions))))
    return replace(config, allowed_directories=roots, project_versions=tuple(versions))


def _attests_inactive(lock_fd: int, runtime: CodexAppServerAdapter, generation: str) -> bool:
    """Combine exclusive host ownership with confirmed supervisor generations."""
    try:
        fcntl.fcntl(lock_fd, fcntl.F_GETFD)
        current_generation = runtime.generation
    except (OSError, RuntimeErrorInfo):
        return False
    checker = getattr(runtime, "attests_inactive", None)
    if checker is not None:
        return checker(generation)
    return generation != current_generation


def _exact(
    params: dict[str, Any], required: set[str], optional: set[str] | None = None
) -> dict[str, Any]:
    allowed = required | (optional or set())
    if not required.issubset(params) or not set(params).issubset(allowed):
        raise RuntimeErrorInfo("invalid_event", "requisição de runtime inválida", False)
    return params


def _public_error(exc: BaseException) -> RuntimeErrorInfo:
    if (
        isinstance(exc, RuntimeErrorInfo)
        and (
            exc.code,
            exc.message,
            exc.retryable,
        )
        in _SAFE_DETAILED_ERRORS
    ):
        return exc
    code = exc.code if isinstance(exc, RuntimeErrorInfo) else "runtime_internal"
    safe = public_error(code)
    return RuntimeErrorInfo(safe["code"], safe["message"], safe["retryable"])
