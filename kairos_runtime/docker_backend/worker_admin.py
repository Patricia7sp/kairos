"""Plano de controle local para o ensaio do administrador de workers."""

from __future__ import annotations

import argparse
import fcntl
import json
import logging
import os
import re
import shutil
import signal
import socket
import socketserver
import stat
import struct
import subprocess
import tempfile
import threading
from collections.abc import Callable
from contextlib import ExitStack, contextmanager
from pathlib import Path

from kairos_runtime.experimental.docker_worker import KERNEL_PROBE, DockerWorker
from kairos_runtime.experimental.worker_policy import (
    APPARMOR_PROTOTYPE,
    IMAGE_ENV_KEYS,
    LABEL,
    SANDBOX_APPARMOR,
    WorkerPolicy,
)
from kairos_runtime.supervisor import EXPECTED_CODEX_VERSION

_SCOPE_LABEL = "io.kairos.worker-admin.scope"
_MODE_LABEL = "io.kairos.worker-admin.mode"
_ID = re.compile(r"[a-f0-9]{32}")
_CONTAINER_ID = re.compile(r"[a-f0-9]{64}")
_MAX_MESSAGE = 2048
_PEER = struct.Struct("3i")
_RESPONSE_STATES = {
    "create": ("running",),
    "status": ("running", "stopped", "absent"),
    "remove": ("absent",),
}
log = logging.getLogger(__name__)


class WorkerAdminUnavailable(RuntimeError):
    """A operação administrativa não pôde ser confirmada."""


class WorkerAdminNotReady(WorkerAdminUnavailable):
    """O administrador autenticado ainda não confirmou prontidão."""


def _peer_uid(connection: socket.socket) -> int:
    _, uid, _ = _PEER.unpack(
        connection.getsockopt(socket.SOL_SOCKET, socket.SO_PEERCRED, _PEER.size)
    )
    return uid


def _unique(pairs):
    result = dict(pairs)
    if len(pairs) != len(result):
        raise ValueError("Pedido ambíguo.")
    return result


def _receive(connection: socket.socket) -> dict:
    response = connection.recv(_MAX_MESSAGE + 1)
    if not response:
        raise ConnectionResetError("Canal administrativo encerrado.")
    return _decode(response)


def _decode(line: bytes) -> dict:
    if len(line) > _MAX_MESSAGE or not line.endswith(b"\n"):
        raise ValueError("Mensagem incompleta.")
    result = json.loads(line.decode("utf-8"), object_pairs_hook=_unique)
    if not isinstance(result, dict):
        raise ValueError("Mensagem inválida.")
    return result


def _send(connection: socket.socket, result: dict) -> None:
    connection.sendall(json.dumps(result, separators=(",", ":")).encode("ascii") + b"\n")


def _exchange(path: Path, admin_uid: int, payload: dict, *, timeout: int) -> dict:
    with socket.socket(socket.AF_UNIX, socket.SOCK_SEQPACKET) as connection:
        connection.settimeout(timeout)
        connection.connect(str(path))
        if _peer_uid(connection) != admin_uid:
            raise PermissionError("Identidade do administrador divergente.")
        _send(connection, payload)
        try:
            return _receive(connection)
        except (ValueError, RecursionError) as exc:
            raise WorkerAdminUnavailable("Resposta administrativa inválida.") from exc


def check_image(path: Path, *, admin_uid: int, image: str) -> None:
    result = _exchange(path, admin_uid, {"op": "ready", "image": image}, timeout=3)
    if result == {"error": "unavailable"}:
        raise WorkerAdminNotReady("Prontidão do administrador ainda não confirmada.")
    if result != {"state": "ready", "image": image}:
        raise WorkerAdminUnavailable("Imagem do administrador indisponível.")


def request(
    path: Path, *, admin_uid: int, operation: str, worker: str, writable: bool | None = None
) -> dict:
    """Envia uma operação sobre o identificador opaco de um worker."""
    payload = {"op": operation, "worker": worker}
    if writable is not None:
        payload["writable"] = writable
    result = _exchange(path, admin_uid, payload, timeout=45)
    if result == {"error": "refused"}:
        raise PermissionError("Operação administrativa recusada.")
    state = result.get("state")
    fields = {"worker", "state"}
    if state == "running":
        fields.add("apparmor")
        if result.get("apparmor") not in (APPARMOR_PROTOTYPE, SANDBOX_APPARMOR):
            raise WorkerAdminUnavailable("AppArmor do worker não confirmado.")
    if (
        result.keys() != fields
        or result.get("worker") != worker
        or state not in _RESPONSE_STATES.get(operation, ())
    ):
        raise WorkerAdminUnavailable("Operação administrativa indisponível.")
    return result


class WorkerAdmin:
    def __init__(
        self,
        docker: Callable[..., str],
        *,
        image_id: str,
        scope: str,
        reservation: Path,
        sandbox: bool = False,
        spawn=None,
    ) -> None:
        WorkerPolicy(image_id, "kairos-worker-" + "0" * 32, sandbox=sandbox)
        if not _ID.fullmatch(scope):
            raise ValueError("Escopo do administrador inválido.")
        self._docker = docker
        self._image = image_id
        self._scope = scope
        self._sandbox = sandbox
        self._reservation = reservation
        self._spawn = spawn
        self._lock = threading.Lock()
        self._streams: set[tuple[str, str]] = set()
        self.stopped = threading.Event()

    def _inspect(self, kind: str, identity: str) -> dict:
        try:
            (details,) = json.loads(self._docker("inspect", "--type", kind, "--", identity))
        except (TypeError, ValueError) as exc:
            raise WorkerAdminUnavailable("Docker não confirmou inspeção.") from exc
        if not isinstance(details, dict):
            raise WorkerAdminUnavailable("Docker não confirmou inspeção.")
        return details

    def _pending_name(self) -> str | None:
        try:
            with self._reservation.open(encoding="ascii") as record:
                name = record.read(64)
        except FileNotFoundError:
            return None
        if not re.fullmatch(r"kairos-worker-[a-f0-9]{32}", name):
            raise WorkerAdminUnavailable("Reserva administrativa inválida.")
        return name

    def _sync_reservation_directory(self) -> None:
        fd = os.open(self._reservation.parent, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
        try:
            os.fsync(fd)
        finally:
            os.close(fd)

    def _reserve(self, name: str) -> None:
        fd = os.open(self._reservation, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600)
        with os.fdopen(fd, "w", encoding="ascii") as record:
            record.write(name)
            record.flush()
            os.fsync(record.fileno())
        self._sync_reservation_directory()

    def _settle_reservation(self) -> None:
        self._reservation.unlink()
        self._sync_reservation_directory()

    def _lookup(self, name: str) -> dict | None:
        matches = self._docker(
            "container",
            "ls",
            "-a",
            "--no-trunc",
            "--filter",
            f"name=^/{name}$",
            "--format",
            "{{.ID}}",
        ).splitlines()
        if not matches:
            return None
        if len(matches) != 1 or not _CONTAINER_ID.fullmatch(matches[0]):
            raise WorkerAdminUnavailable("Identidade Docker ambígua.")
        details = self._inspect("container", matches[0])
        labels = details.get("Config", {}).get("Labels") or {}
        if (
            details.get("Id") != matches[0]
            or details.get("Name") != "/" + name
            or details.get("Image") != self._image
            or labels.get(_SCOPE_LABEL) != self._scope
            or labels.get(LABEL) != "prototype"
            or labels.get(_MODE_LABEL) not in ("read", "write")
        ):
            raise PermissionError("Worker fora da autoridade da instância.")
        self._policy(name, details).validate(details, require_running=False)
        return details

    def _policy(self, name: str, details: dict) -> WorkerPolicy:
        writable = details["Config"]["Labels"][_MODE_LABEL] == "write"
        return WorkerPolicy(self._image, name, writable=writable, sandbox=self._sandbox)

    def _running(self, name: str, details: dict) -> dict:
        self._policy(name, details).validate(details)
        identity = details["Id"]
        evidence = json.loads(
            self._docker("exec", identity, "/usr/local/bin/python", "-I", "-c", KERNEL_PROBE)
        )
        profile = SANDBOX_APPARMOR if self._sandbox else APPARMOR_PROTOTYPE
        DockerWorker._validate_kernel(evidence, apparmor_profile=profile)
        if self._docker("exec", identity, "codex", "--version").strip() != EXPECTED_CODEX_VERSION:
            raise ValueError("Versão Codex incompatível.")
        return {"state": "running", "apparmor": profile}

    def _check_image(self):
        image = self._inspect("image", self._image)
        config = image.get("Config", {})
        if (
            image.get("Id") != self._image
            or any(config.get(key) for key in ("Volumes", "ExposedPorts", "OnBuild"))
            or any(entry.partition("=")[0] not in IMAGE_ENV_KEYS for entry in config.get("Env", []))
        ):
            raise PermissionError("Imagem não atende à política de worker.")

    def _create(self, name: str, writable: bool, details: dict | None) -> dict:
        mode = "write" if writable else "read"
        if details is None:
            if self._docker(
                "container", "ls", "-aq", "--filter", f"label={_SCOPE_LABEL}={self._scope}"
            ).strip():
                raise WorkerAdminUnavailable("Limite de um worker neste ensaio.")
            self._check_image()
            args = WorkerPolicy(
                self._image, name, writable=writable, sandbox=self._sandbox
            ).create_args()
            self._reserve(name)
            identity = self._docker(
                *args[:-2],
                "--label",
                f"{_SCOPE_LABEL}={self._scope}",
                "--label",
                f"{_MODE_LABEL}={mode}",
                *args[-2:],
            ).strip()
            if not _CONTAINER_ID.fullmatch(identity):
                raise WorkerAdminUnavailable("Criação não confirmada.")
            details = self._lookup(name)
            if details is None or details["Id"] != identity:
                raise WorkerAdminUnavailable("Identidade da criação divergente.")
            self._settle_reservation()
        if details["Config"]["Labels"][_MODE_LABEL] != mode:
            raise PermissionError("Modo do worker divergente.")
        if details["State"].get("Status") == "created":
            self._docker("start", "--", details["Id"])
            details = self._lookup(name)
        if details is None:
            raise WorkerAdminUnavailable("Worker não encontrado após início.")
        return self._running(name, details)

    def dispatch(self, payload: dict) -> dict:
        with self._lock:
            if payload.keys() == {"op", "image"} and payload["op"] == "ready":
                if payload["image"] != self._image:
                    raise PermissionError("Imagem do broker divergente.")
                self._check_image()
                return {"state": "ready", "image": self._image}
            return self._control(payload)

    def _control(self, payload: dict) -> dict:
        op, worker = payload.get("op"), payload.get("worker")
        if (
            op not in ("create", "status", "remove")
            or not isinstance(worker, str)
            or not _ID.fullmatch(worker)
            or payload.keys()
            != ({"op", "worker", "writable"} if op == "create" else {"op", "worker"})
            or (op == "create" and type(payload["writable"]) is not bool)
        ):
            raise ValueError("Operação de worker inválida.")
        name = "kairos-worker-" + worker
        details = self._lookup(name)
        pending = self._pending_name()
        if pending == name:
            if details is None:
                raise WorkerAdminUnavailable("Criação anterior não confirmada.")
            self._settle_reservation()
        elif pending is not None and op == "create" and details is None:
            raise WorkerAdminUnavailable("Criação anterior não confirmada.")
        if op == "create":
            result = self._create(name, payload["writable"], details)
        elif op == "remove" and details is not None:
            self._docker("rm", "--force", "--", details["Id"])
            if self._lookup(name) is not None:
                raise WorkerAdminUnavailable("Remoção não confirmada.")
            result = {"state": "absent"}
        elif details is None:
            result = {"state": "absent"}
        elif details["State"].get("Running") is True:
            result = self._running(name, details)
        else:
            result = {"state": "stopped"}
        return {"worker": worker, **result}

    def stream(self, payload: dict, descriptors: list[int], connection: socket.socket) -> dict:
        from .worker_stream import _IMPORTS, run_stream, stream_command

        worker = payload.get("worker")
        if not isinstance(worker, str) or not _ID.fullmatch(worker):
            raise ValueError("Identificador de worker inválido.")
        if self._spawn is None:
            raise WorkerAdminUnavailable("Fluxos administrativos indisponíveis.")
        name = "kairos-worker-" + worker
        with self._lock:
            details = self._lookup(name)
            if details is None:
                raise PermissionError("Worker indisponível.")
            policy = self._policy(name, details)
            policy.validate(details)
            command = stream_command(payload, writable=policy.writable, identity=details["Id"])
            operation = payload["op"]
            slot = ("", "import") if operation in _IMPORTS else (worker, operation)
            if slot in self._streams or len(self._streams) >= 4 or self.stopped.is_set():
                raise WorkerAdminUnavailable("Fluxos administrativos ocupados.")
            self._streams.add(slot)
        try:
            code = run_stream(
                self._spawn,
                command,
                descriptors,
                connection,
                operation=operation,
                stopped=self.stopped.is_set,
            )
            return {"returncode": code}
        finally:
            with self._lock:
                self._streams.remove(slot)


def serve_request(connection: socket.socket, *, broker_uid: int, manager: WorkerAdmin) -> None:
    from .worker_stream import receive_request

    try:
        if _peer_uid(connection) != broker_uid:
            _send(connection, {"error": "refused"})
            return
        try:
            with ExitStack() as stack:
                message, descriptors = receive_request(connection, stack)
                result = (
                    manager.stream(message, descriptors, connection)
                    if descriptors
                    else manager.dispatch(message)
                )
        except (PermissionError, ValueError, RecursionError):
            result = {"error": "refused"}
        except (
            OSError,
            WorkerAdminUnavailable,
            subprocess.SubprocessError,
            KeyError,
            TypeError,
            AttributeError,
        ) as exc:
            log.warning("worker_admin_operation_failed type=%s", type(exc).__name__)
            result = {"error": "unavailable"}
        _send(connection, result)
    except OSError as exc:
        log.warning("worker_admin_transport_closed type=%s", type(exc).__name__)


def listener_ready(path: Path) -> bool:
    try:
        with socket.socket(socket.AF_UNIX, socket.SOCK_SEQPACKET) as probe:
            probe.settimeout(1)
            probe.connect(str(path))
            return _peer_uid(probe) == os.getuid() and _receive(probe) == {"error": "refused"}
    except (OSError, ValueError, RecursionError):
        return False


def _remove_stale_socket(path: Path) -> None:
    try:
        observed = path.lstat()
    except FileNotFoundError:
        return
    if not stat.S_ISSOCK(observed.st_mode) or observed.st_uid != os.getuid():
        raise PermissionError("Canal administrativo existente sem autoridade.")
    with socket.socket(socket.AF_UNIX, socket.SOCK_SEQPACKET) as probe:
        probe.settimeout(1)
        try:
            probe.connect(str(path))
        except ConnectionRefusedError:
            current = path.lstat()
            if (current.st_dev, current.st_ino) != (observed.st_dev, observed.st_ino):
                raise PermissionError("Canal administrativo alterado.") from None
            path.unlink()
        else:
            raise BlockingIOError("Canal administrativo já ativo.")


@contextmanager
def _exclusive_socket(path: Path):
    observed = path.parent.lstat()
    if (
        not stat.S_ISDIR(observed.st_mode)
        or observed.st_uid != os.getuid()
        or observed.st_mode & 0o022
    ):
        raise PermissionError("Diretório administrativo gravável por outra identidade.")
    fd = os.open(
        path.with_suffix(".lock"),
        os.O_RDWR | os.O_CREAT | os.O_NOFOLLOW | os.O_NONBLOCK | os.O_CLOEXEC,
        0o600,
    )
    try:
        lock_metadata = os.fstat(fd)
        if (
            not stat.S_ISREG(lock_metadata.st_mode)
            or lock_metadata.st_uid != os.getuid()
            or lock_metadata.st_nlink != 1
            or lock_metadata.st_mode & 0o077
        ):
            raise PermissionError("Reserva exclusiva do canal inválida.")
        fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        _remove_stale_socket(path)
        yield
    finally:
        os.close(fd)


def _serve(path: Path, broker_uid: int, manager: WorkerAdmin) -> None:
    class Handler(socketserver.BaseRequestHandler):
        def handle(self):
            self.request.settimeout(2)
            serve_request(self.request, broker_uid=broker_uid, manager=manager)

    class Server(socketserver.ThreadingMixIn, socketserver.UnixStreamServer):
        socket_type = socket.SOCK_SEQPACKET
        slots = threading.BoundedSemaphore(8)

        def process_request(self, request, client_address):
            if not self.slots.acquire(blocking=False):
                self.shutdown_request(request)
                return
            try:
                super().process_request(request, client_address)
            except BaseException:
                self.slots.release()
                raise

        def process_request_thread(self, request, client_address):
            try:
                super().process_request_thread(request, client_address)
            finally:
                self.slots.release()

    def stop(*_):
        manager.stopped.set()

    signal.signal(signal.SIGTERM, stop)
    signal.signal(signal.SIGINT, stop)
    with _exclusive_socket(path), Server(str(path), Handler) as server:
        bound = path.lstat()
        if not stat.S_ISSOCK(bound.st_mode) or bound.st_uid != os.getuid():
            raise PermissionError("Canal administrativo criado sem autoridade.")
        try:
            path.chmod(0o660)
            server.timeout = 0.5
            while not manager.stopped.is_set():
                server.handle_request()
        finally:
            current = path.lstat()
            if (
                not stat.S_ISSOCK(current.st_mode)
                or current.st_uid != os.getuid()
                or (current.st_dev, current.st_ino) != (bound.st_dev, bound.st_ino)
            ):
                raise PermissionError("Canal administrativo alterado durante execução.")
            path.unlink()


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--socket", type=Path, required=True)
    parser.add_argument("--broker-uid", type=int, required=True)
    parser.add_argument("--image-id", required=True)
    parser.add_argument("--scope", required=True)
    parser.add_argument(
        "--sandbox", action="store_true", default=os.environ.get("KAIROS_WORKER_SANDBOX") == "1"
    )
    args = parser.parse_args()
    logging.basicConfig(level=logging.INFO)
    os.umask(0o077)
    binary = shutil.which("docker")
    if (
        not binary
        or not args.socket.is_absolute()
        or args.broker_uid in (0, os.getuid())
        or args.broker_uid < 0
        or os.getuid() == 0
    ):
        return 1
    try:
        with tempfile.TemporaryDirectory(prefix="kairos-worker-admin-") as config:
            prefix = (binary, "--config", config, "--host", "unix:///var/run/docker.sock")
            environment = {"PATH": os.defpath, "LANG": "C.UTF-8"}

            def docker(*command):
                result = subprocess.run(  # noqa: S603 - CLI e opções construídas pelo serviço
                    (*prefix, *command),
                    env=environment,
                    check=True,
                    timeout=8,
                    text=True,
                    stdout=subprocess.PIPE,
                    stderr=subprocess.DEVNULL,
                )
                return result.stdout

            def spawn(command, stdin, stdout):
                return subprocess.Popen(  # noqa: S603 - operações fixas do administrador
                    (*prefix, *command),
                    env=environment,
                    stdin=stdin,
                    stdout=stdout,
                    stderr=subprocess.DEVNULL,
                )

            manager = WorkerAdmin(
                docker,
                image_id=args.image_id,
                scope=args.scope,
                sandbox=args.sandbox,
                reservation=args.socket.with_suffix(".pending"),
                spawn=spawn,
            )
            _serve(args.socket, args.broker_uid, manager)
    except (OSError, ValueError) as exc:
        log.error("worker_admin_unavailable type=%s", type(exc).__name__)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
