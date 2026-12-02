"""Plano de controle local para o ensaio do administrador de workers."""

from __future__ import annotations

import argparse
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
from collections.abc import Callable
from pathlib import Path

from kairos_runtime.experimental.docker_worker import KERNEL_PROBE, DockerWorker
from kairos_runtime.experimental.worker_policy import (
    APPARMOR_PROTOTYPE,
    IMAGE_ENV_KEYS,
    LABEL,
    SANDBOX_APPARMOR,
    WorkerPolicy,
)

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
    line = connection.recv(_MAX_MESSAGE + 1)
    if len(line) > _MAX_MESSAGE or not line.endswith(b"\n"):
        raise ValueError("Mensagem incompleta.")
    result = json.loads(line.decode("utf-8"), object_pairs_hook=_unique)
    if not isinstance(result, dict):
        raise ValueError("Mensagem inválida.")
    return result


def _send(connection: socket.socket, result: dict) -> None:
    connection.sendall(json.dumps(result, separators=(",", ":")).encode("ascii") + b"\n")


def request(
    path: Path, *, admin_uid: int, operation: str, worker: str, writable: bool | None = None
) -> dict:
    """Envia uma operação sobre o identificador opaco de um worker."""
    payload = {"op": operation, "worker": worker}
    if writable is not None:
        payload["writable"] = writable
    with socket.socket(socket.AF_UNIX, socket.SOCK_SEQPACKET) as connection:
        connection.settimeout(45)
        connection.connect(str(path))
        if _peer_uid(connection) != admin_uid:
            raise PermissionError("Identidade do administrador divergente.")
        _send(connection, payload)
        try:
            result = _receive(connection)
        except (ValueError, RecursionError) as exc:
            raise WorkerAdminUnavailable("Resposta administrativa inválida.") from exc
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
    ) -> None:
        WorkerPolicy(image_id, "kairos-worker-" + "0" * 32, sandbox=sandbox)
        if not _ID.fullmatch(scope):
            raise ValueError("Escopo do administrador inválido.")
        self._docker = docker
        self._image = image_id
        self._scope = scope
        self._sandbox = sandbox
        self._reservation = reservation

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
        return {"state": "running", "apparmor": profile}

    def _create(self, name: str, writable: bool, details: dict | None) -> dict:
        mode = "write" if writable else "read"
        if details is None:
            if self._docker(
                "container", "ls", "-aq", "--filter", f"label={_SCOPE_LABEL}={self._scope}"
            ).strip():
                raise WorkerAdminUnavailable("Limite de um worker neste ensaio.")
            image = self._inspect("image", self._image)
            config = image.get("Config", {})
            if (
                image.get("Id") != self._image
                or any(config.get(key) for key in ("Volumes", "ExposedPorts", "OnBuild"))
                or any(
                    entry.partition("=")[0] not in IMAGE_ENV_KEYS for entry in config.get("Env", [])
                )
            ):
                raise PermissionError("Imagem não atende à política de worker.")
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


def serve_request(connection: socket.socket, *, broker_uid: int, manager: WorkerAdmin) -> None:
    try:
        if _peer_uid(connection) != broker_uid:
            _send(connection, {"error": "refused"})
            return
        try:
            result = manager.dispatch(_receive(connection))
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


def _serve(path: Path, broker_uid: int, manager: WorkerAdmin) -> None:
    observed = path.parent.lstat()
    if (
        not stat.S_ISDIR(observed.st_mode)
        or observed.st_uid != os.getuid()
        or observed.st_mode & 0o022
    ):
        raise PermissionError("Diretório administrativo gravável por outra identidade.")

    class Handler(socketserver.BaseRequestHandler):
        def handle(self):
            self.request.settimeout(2)
            serve_request(self.request, broker_uid=broker_uid, manager=manager)

    class Server(socketserver.UnixStreamServer):
        socket_type = socket.SOCK_SEQPACKET

    stopping = False

    def stop(*_):
        nonlocal stopping
        stopping = True

    signal.signal(signal.SIGTERM, stop)
    signal.signal(signal.SIGINT, stop)
    with Server(str(path), Handler) as server:
        try:
            path.chmod(0o660)
            server.timeout = 0.5
            while not stopping:
                server.handle_request()
        finally:
            path.unlink()


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--socket", type=Path, required=True)
    parser.add_argument("--broker-uid", type=int, required=True)
    parser.add_argument("--image-id", required=True)
    parser.add_argument("--scope", required=True)
    parser.add_argument("--sandbox", action="store_true")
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

            def docker(*command):
                result = subprocess.run(  # noqa: S603 - CLI e opções construídas pelo serviço
                    (binary, "--config", config, "--host", "unix:///var/run/docker.sock", *command),
                    env={"PATH": os.defpath, "LANG": "C.UTF-8"},
                    check=True,
                    timeout=8,
                    text=True,
                    stdout=subprocess.PIPE,
                    stderr=subprocess.DEVNULL,
                )
                return result.stdout

            manager = WorkerAdmin(
                docker,
                image_id=args.image_id,
                scope=args.scope,
                sandbox=args.sandbox,
                reservation=args.socket.with_suffix(".pending"),
            )
            _serve(args.socket, args.broker_uid, manager)
    except (OSError, ValueError) as exc:
        log.error("worker_admin_unavailable type=%s", type(exc).__name__)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
