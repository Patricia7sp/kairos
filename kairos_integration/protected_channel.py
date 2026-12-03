"""Canal Unix da E1.4b. O executor recebe apenas operações sobre seu catálogo local."""

from __future__ import annotations

import json
import math
import re
import socket
import sqlite3
import struct
from dataclasses import asdict, dataclass
from pathlib import Path

from kairos_state.repositories.chat_approvals import (
    ChatApprovalCapacity,
    ChatApprovalDenied,
    ChatApprovalLedger,
    ChatApprovalRequest,
    ProtectedChatTurn,
    TurnLeaseFence,
)
from kairos_tools.protected_chat_create import TEMPLATE, CreateTarget, ProtectedChatCreate

_VERSION = 1
_LIMIT = 2048
_RECEIPT = re.compile(r"[a-f0-9]{32}")
_OUTCOMES = {"succeeded", "not_executed", "effect_unknown"}


@dataclass(frozen=True, slots=True)
class CatalogDestination:
    relative: str
    generation: str


def peer_uid(connection: socket.socket) -> int:
    size = struct.calcsize("3i")
    _, uid, _ = struct.unpack(
        "3i", connection.getsockopt(socket.SOL_SOCKET, socket.SO_PEERCRED, size)
    )
    return uid


def _unique(pairs):
    result = dict(pairs)
    if len(result) != len(pairs):
        raise ValueError("Mensagem ambígua.")
    return result


def receive_message(connection: socket.socket) -> dict:
    with connection.makefile("rb") as wire:
        line = wire.readline(_LIMIT + 1)
    if len(line) > _LIMIT or not line.endswith(b"\n"):
        raise ValueError("Mensagem local incompleta ou além do limite.")
    data = json.loads(line.decode("utf-8"), object_pairs_hook=_unique)
    if not isinstance(data, dict):
        raise ValueError("Mensagem local inválida.")
    return data


def _send(connection: socket.socket, message: dict) -> None:
    connection.sendall(json.dumps(message, separators=(",", ":")).encode("ascii") + b"\n")


def _parse_turn(data, session: str) -> ProtectedChatTurn:
    if not isinstance(data, dict) or data.keys() != {"lease", "connection", "boot", "generation"}:
        raise ValueError("Turno local inválido.")
    lease = data["lease"]
    if (
        not isinstance(lease, dict)
        or lease.keys() != {"session", "holder"}
        or lease["session"] != session
        or not all(
            type(value) is str and 0 < len(value) <= 128
            for value in (lease["holder"], data["connection"], data["boot"], data["generation"])
        )
    ):
        raise ValueError("Vínculo local inválido.")
    return ProtectedChatTurn(
        TurnLeaseFence(session, lease["holder"]),
        data["connection"],
        data["boot"],
        data["generation"],
    )


def _operate(writer: ProtectedChatCreate, session: str, target: CreateTarget, data: dict) -> dict:
    if type(data.get("version")) is not int or data["version"] != _VERSION:
        raise ValueError("Versão local inválida.")
    op = data.get("op")
    if op == "ready" and data.keys() == {"version", "op"}:
        return {"ready": True}
    fields = {"version", "op", "turn", "generation"}
    generation = data.get("generation")
    if not isinstance(generation, str) or not _RECEIPT.fullmatch(generation):
        raise ValueError("Geração do catálogo inválida.")
    turn = _parse_turn(data.get("turn"), session)
    if op == "prepare" and data.keys() == fields:
        writer.verify_catalog(session, target, generation)
        return asdict(writer.prepare(turn, target, TEMPLATE))
    if op == "execute" and data.keys() == fields | {"request"}:
        request = data["request"]
        if isinstance(request, str) and _RECEIPT.fullmatch(request):
            writer.verify_catalog(session, target, generation)
            return {"state": writer.execute(turn, request, target)}
    raise ValueError("Operação local inválida.")


def handle_executor_connection(
    connection: socket.socket,
    coordinator_uid: int,
    writer: ProtectedChatCreate,
    session: str,
    target: CreateTarget,
) -> None:
    if peer_uid(connection) != coordinator_uid:
        _send(connection, {"error": "denied"})
        return
    try:
        result = _operate(writer, session, target, receive_message(connection))
    except (ChatApprovalDenied, ValueError, RecursionError):
        result = {"error": "denied"}
    except ChatApprovalCapacity:
        result = {"error": "capacity"}
    except sqlite3.Error:
        result = {"error": "unavailable"}
    _send(connection, result)


class SocketProtectedWriter:
    def __init__(
        self,
        path: Path,
        executor_uid: int,
        ledger: ChatApprovalLedger,
        destination: CatalogDestination,
    ) -> None:
        self.ledger = ledger
        self._path = path
        self._executor_uid = executor_uid
        self._destination = destination

    def _exchange(self, message: dict, *, timeout: float) -> dict:
        with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as connection:
            connection.settimeout(timeout)
            connection.connect(str(self._path))
            if peer_uid(connection) != self._executor_uid:
                raise OSError("Identidade do executor protegido divergente.")
            _send(connection, message)
            try:
                return receive_message(connection)
            except (ValueError, RecursionError):
                raise OSError("Resposta do executor protegido inválida.") from None

    def ready(self) -> bool:
        try:
            return self._exchange({"version": _VERSION, "op": "ready"}, timeout=1) == {
                "ready": True
            }
        except OSError:
            return False

    def _call(self, op: str, turn: ProtectedChatTurn, **fields) -> dict:
        result = self._exchange(
            {
                "version": _VERSION,
                "op": op,
                "turn": asdict(turn),
                "generation": self._destination.generation,
                **fields,
            },
            timeout=5,
        )
        if result == {"error": "denied"}:
            raise ChatApprovalDenied()
        if result == {"error": "capacity"}:
            raise ChatApprovalCapacity()
        if "error" in result:
            raise OSError("Executor protegido indisponível.")
        return result

    def prepare(
        self, turn: ProtectedChatTurn, target: CatalogDestination, content: bytes
    ) -> ChatApprovalRequest:
        if target != self._destination or type(content) is not bytes or content != TEMPLATE:
            raise ChatApprovalDenied()
        result = self._call("prepare", turn)
        if result.keys() == {"id", "expires_at"}:
            identifier, expiry = result["id"], result["expires_at"]
            if (
                isinstance(identifier, str)
                and _RECEIPT.fullmatch(identifier)
                and type(expiry) is float
                and math.isfinite(expiry)
            ):
                return ChatApprovalRequest(identifier, expiry)
        raise OSError("Resposta de preparação inválida.")

    def execute(self, turn: ProtectedChatTurn, request: str, target: CatalogDestination) -> str:
        if target != self._destination:
            raise ChatApprovalDenied()
        result = self._call("execute", turn, request=request)
        state = result.get("state")
        if result.keys() == {"state"} and isinstance(state, str) and state in _OUTCOMES:
            return state
        raise OSError("Recibo do executor protegido inválido.")
