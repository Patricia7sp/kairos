"""Operações fixas e pipes locais para as sessões do broker."""

from __future__ import annotations

import argparse
import fcntl
import json
import os
import re
import select
import socket
import stat
import subprocess
import sys
import time
from array import array
from contextlib import ExitStack
from dataclasses import dataclass
from pathlib import Path

from kairos_runtime.experimental.worker_policy import ENVIRONMENT

from .archives import MAX_ARCHIVE_BYTES, validate_archive
from .worker_admin import (
    _MAX_MESSAGE,
    _decode,
    _peer_uid,
    _receive,
    check_image,
    request,
)

_IMPORTS = {"import-workspace", "restore-home"}
_SESSION_STREAMS = {"bridge", "app-server"}
_CODEX_HOME = ENVIRONMENT["CODEX_HOME"]
_PIPES = array("i", [0, 1])


def receive_request(connection: socket.socket, stack: ExitStack) -> tuple[dict, list[int]]:
    packet, ancillary, flags, _ = connection.recvmsg(
        _MAX_MESSAGE + 1, socket.CMSG_SPACE(_PIPES.itemsize * 2), socket.MSG_CMSG_CLOEXEC
    )
    descriptors = array("i")
    for level, kind, data in ancillary:
        if (level, kind) != (socket.SOL_SOCKET, socket.SCM_RIGHTS):
            continue
        received = array("i")
        received.frombytes(data[: len(data) - len(data) % received.itemsize])
        for fd in received:
            stack.callback(os.close, fd)
        descriptors.extend(received)
    if flags & (socket.MSG_CTRUNC | socket.MSG_TRUNC):
        raise ValueError("Pedido administrativo truncado.")
    if descriptors:
        if len(descriptors) != 2:
            raise ValueError("O canal exige dois pipes.")
        for fd, mode in zip(descriptors, (os.O_RDONLY, os.O_WRONLY), strict=True):
            if (
                not stat.S_ISFIFO(os.fstat(fd).st_mode)
                or not os.readlink(f"/proc/self/fd/{fd}").startswith("pipe:[")
                or fcntl.fcntl(fd, fcntl.F_GETFL) & os.O_ACCMODE != mode
            ):
                raise ValueError("Descritor de sessão inválido.")
    return _decode(packet), list(descriptors)


def stream_command(payload: dict, *, writable: bool, identity: str) -> list[str]:
    from .worker import _EXPORT, _QUIESCE, _TRUSTED_ROOT, server_args

    op = payload.get("op")
    if payload.keys() != ({"op", "worker", "model"} if op == "app-server" else {"op", "worker"}):
        raise ValueError("Pedido de sessão inválido.")
    python = "/usr/local/bin/python"
    if op == "initialize-home":
        return ["exec", identity, "mkdir", "-m", "0700", _CODEX_HOME]
    if op == "import-workspace":
        user = "10000:10000" if writable else "0:0"
        return [
            "exec",
            "-i",
            "--user",
            user,
            identity,
            "tar",
            "--extract",
            "--no-same-owner",
            "--no-same-permissions",
            "-C",
            "/workspace",
        ]
    if op == "restore-home":
        return [
            "exec",
            "-i",
            identity,
            "tar",
            "--extract",
            "--no-same-owner",
            "--no-same-permissions",
            "-C",
            _CODEX_HOME,
        ]
    if op == "bridge":
        return ["exec", "-i", identity, python, "-I", "-u", f"{_TRUSTED_ROOT}/model_bridge.py"]
    if op == "app-server":
        model = payload["model"]
        if not isinstance(model, str) or not 1 <= len(model) <= 256 or "\0" in model:
            raise ValueError("Modelo de sessão inválido.")
        return [
            "exec",
            "-i",
            identity,
            "codex",
            "app-server",
            *server_args(model),
            "--listen",
            "stdio://",
        ]
    if op == "quiesce":
        return ["exec", identity, python, "-I", "-c", _QUIESCE]
    if op in ("export-workspace", "export-home"):
        root = "/workspace" if op == "export-workspace" else _CODEX_HOME
        return ["exec", identity, python, "-I", "-u", "-c", _EXPORT, root]
    raise ValueError("Operação de sessão inválida.")


def _archive(fd: int, connection: socket.socket) -> bytes:
    deadline = time.monotonic() + 14
    output = bytearray()
    while len(output) <= MAX_ARCHIVE_BYTES:
        ready, _, _ = select.select([fd, connection], [], [], max(0, deadline - time.monotonic()))
        if fd not in ready or connection in ready or time.monotonic() >= deadline:
            raise TimeoutError("Importação interrompida.")
        chunk = os.read(fd, min(65536, MAX_ARCHIVE_BYTES + 1 - len(output)))
        if not chunk:
            return validate_archive(bytes(output))
        output.extend(chunk)
    raise ValueError("Importação excede o limite do checkpoint.")


def run_stream(spawn, command, descriptors, connection, *, operation, stopped) -> int:
    source, output = descriptors
    archive = _archive(source, connection) if operation in _IMPORTS else None
    interactive = operation in _SESSION_STREAMS
    stdin = (
        subprocess.PIPE if archive is not None else source if interactive else subprocess.DEVNULL
    )
    with spawn(command, stdin, output) as process:
        try:
            if archive is not None:
                process.communicate(archive, timeout=15)
            else:
                deadline = None if interactive else time.monotonic() + 26
                while process.poll() is None:
                    readable, _, _ = select.select([connection], [], [], 0.15)
                    if (
                        readable
                        or stopped()
                        or (deadline is not None and time.monotonic() >= deadline)
                    ):
                        raise TimeoutError("Fluxo administrativo interrompido.")
        finally:
            if process.poll() is None:
                process.kill()
                process.wait()
        return process.returncode if 0 <= process.returncode <= 255 else 1


@dataclass(frozen=True, slots=True)
class WorkerAdminClient:
    path: Path
    uid: int

    @classmethod
    def from_environment(cls) -> WorkerAdminClient | None:
        location = os.environ.get("KAIROS_WORKER_ADMIN_SOCKET")
        identity = os.environ.get("KAIROS_WORKER_ADMIN_UID")
        if location is None and identity is None:
            return None
        if (
            not location
            or not Path(location).is_absolute()
            or identity is None
            or not re.fullmatch(r"[1-9][0-9]{0,8}", identity)
            or int(identity) == os.getuid()
        ):
            raise ValueError("Canal administrativo do broker inválido.")
        return cls(Path(location), int(identity))

    def ready(self, image: str) -> None:
        if any(Path(path).exists() for path in ("/var/run/docker.sock", "/run/docker.sock")):
            raise PermissionError("Broker mediado com acesso direto ao Docker.")
        check_image(self.path, admin_uid=self.uid, image=image)

    def control(self, operation: str, worker: str, **fields) -> dict:
        return request(self.path, admin_uid=self.uid, operation=operation, worker=worker, **fields)

    def command(self, worker: str, operation: str, *, model: str | None = None) -> tuple[str, ...]:
        args = () if model is None else ("--model", model)
        return (
            sys.executable,
            "-I",
            "-B",
            "-m",
            __name__,
            str(self.path),
            str(self.uid),
            worker,
            operation,
            *args,
        )


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("socket", type=Path)
    parser.add_argument("uid", type=int)
    parser.add_argument("worker")
    parser.add_argument("operation")
    parser.add_argument("--model")
    args = parser.parse_args()
    payload = {"op": args.operation, "worker": args.worker}
    if args.model is not None:
        payload["model"] = args.model
    try:
        with socket.socket(socket.AF_UNIX, socket.SOCK_SEQPACKET) as connection:
            connection.settimeout(5)
            connection.connect(str(args.socket))
            if _peer_uid(connection) != args.uid:
                return 1
            packet = json.dumps(payload, separators=(",", ":")).encode("ascii") + b"\n"
            socket.send_fds(connection, [packet], _PIPES)
            connection.settimeout(None if args.operation in _SESSION_STREAMS else 36)
            result = _receive(connection)
        code = result.get("returncode")
        if result.keys() == {"returncode"} and type(code) is int and 0 <= code <= 255:
            return code
    except (OSError, ValueError, RecursionError):
        pass
    return 1


if __name__ == "__main__":
    raise SystemExit(main())
