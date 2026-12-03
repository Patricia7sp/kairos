"""Entrada dedicada do executor de catálogo, com administração pelo Linux."""

from __future__ import annotations

import argparse
import logging
import os
import signal
import socket
import sqlite3
import stat
from contextlib import closing

from kairos_filesystem.contract import FilesystemError
from kairos_filesystem.lock import filesystem_lock
from kairos_integration.protected_channel import handle_executor_connection
from kairos_integration.protected_deployment import (
    CATALOG,
    CHANNEL,
    COORDINATOR_UID,
    DATABASE,
    EXECUTOR_UID,
    KEY,
    PROTECTED_GID,
    environment,
)
from kairos_state.connection import connect, initialize_schema
from kairos_state.repositories.chat_approvals import ChatApprovalLedger
from kairos_tools.protected_chat_create import CreateTarget, ProtectedChatCreate

logger = logging.getLogger(__name__)


def _key() -> bytes:
    fd = os.open(KEY, os.O_RDONLY | os.O_NOFOLLOW | os.O_CLOEXEC | os.O_NONBLOCK)
    with os.fdopen(fd, "rb") as source:
        observed = os.fstat(source.fileno())
        if (
            not stat.S_ISREG(observed.st_mode)
            or observed.st_uid != EXECUTOR_UID
            or observed.st_nlink != 1
            or observed.st_mode & 0o077
            or not os.fstatvfs(source.fileno()).f_flag & os.ST_RDONLY
        ):
            raise PermissionError("Chave protegida sem isolamento.")
        key = source.read(33)
        if len(key) != 32:
            raise ValueError("Tamanho inválido da chave protegida.")
        return key


def _directory(path, mode):
    observed = path.lstat()
    if (
        not stat.S_ISDIR(observed.st_mode)
        or (observed.st_uid, observed.st_gid) != (EXECUTOR_UID, PROTECTED_GID)
        or stat.S_IMODE(observed.st_mode) != mode
    ):
        raise PermissionError("Diretório da composição protegida sem isolamento.")


def _initialize(session: str, ledger: ChatApprovalLedger):
    _directory(DATABASE.parent, 0o2770)
    try:
        DATABASE.touch(mode=0o660, exist_ok=False)
    except FileExistsError:
        pass
    observed = DATABASE.lstat()
    if (
        not stat.S_ISREG(observed.st_mode)
        or (observed.st_uid, observed.st_gid) != (EXECUTOR_UID, PROTECTED_GID)
        or observed.st_nlink != 1
        or stat.S_IMODE(observed.st_mode) != 0o660
    ):
        raise PermissionError("SQLite protegido sem isolamento.")
    with closing(connect(DATABASE)) as connection:
        if connection.execute("PRAGMA journal_mode").fetchone()[0] != "wal":
            raise OSError("SQLite protegido não iniciou em WAL.")
        initialize_schema(connection)
    ledger.initialize()
    ledger.revoke(session)
    ledger.reconcile()


def _remove_stale_socket() -> None:
    try:
        observed = CHANNEL.lstat()
    except FileNotFoundError:
        return
    if not stat.S_ISSOCK(observed.st_mode) or (observed.st_uid, observed.st_gid) != (
        EXECUTOR_UID,
        PROTECTED_GID,
    ):
        raise PermissionError("Socket existente sem autoridade do executor.")
    with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as probe:
        probe.settimeout(1)
        try:
            probe.connect(str(CHANNEL))
        except ConnectionRefusedError:
            if not os.path.samestat(observed, CHANNEL.lstat()):
                raise PermissionError(
                    "Socket do executor substituído durante a verificação."
                ) from None
            CHANNEL.unlink()
        else:
            raise BlockingIOError("Canal do executor já ativo.")


def _serve(writer: ProtectedChatCreate, session: str, target: CreateTarget) -> None:
    _directory(CHANNEL.parent, 0o2750)
    with filesystem_lock(CHANNEL.parent, "executor.lock", timeout=0):
        _remove_stale_socket()
        _initialize(session, writer.ledger)
        _listen(writer, session, target)


def _listen(writer: ProtectedChatCreate, session: str, target: CreateTarget) -> None:
    stopping = False

    def stop(*_):
        nonlocal stopping
        stopping = True

    signal.signal(signal.SIGTERM, stop)
    signal.signal(signal.SIGINT, stop)
    with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as listener:
        listener.bind(str(CHANNEL))
        observed = CHANNEL.lstat()
        try:
            CHANNEL.chmod(0o660)
            listener.listen(8)
            listener.settimeout(0.5)
            logger.info("protected_executor_ready")
            while not stopping:
                try:
                    connection, _ = listener.accept()
                except TimeoutError:
                    continue
                with connection:
                    connection.settimeout(3)
                    try:
                        handle_executor_connection(
                            connection, COORDINATOR_UID, writer, session, target
                        )
                    except OSError as exc:
                        logger.warning(
                            "protected_executor_transport_error type=%s", type(exc).__name__
                        )
        finally:
            if os.path.samestat(observed, CHANNEL.lstat()):
                CHANNEL.unlink()


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="command", required=True)
    commands.add_parser("serve")
    commands.add_parser("revoke")
    commands.add_parser("retire")
    registration = commands.add_parser("register")
    registration.add_argument("--project", required=True)
    registration.add_argument("--label", required=True)
    commands.add_parser("grant").add_argument("--expires-at", type=float, required=True)
    args = parser.parse_args()
    logging.basicConfig(level=logging.INFO)
    os.umask(0o007)
    try:
        session, filename = environment(EXECUTOR_UID)
        ledger = ChatApprovalLedger(DATABASE)
        if args.command == "revoke":
            ledger.revoke(session)
            return 0
        if args.command == "retire":
            ledger.retire_catalog(session)
            return 0
        writer = ProtectedChatCreate(ledger, _key())
        target = writer.observe(CATALOG, filename)
        if args.command == "register":
            writer.register_catalog(session, target, args.project, args.label)
        elif args.command == "grant":
            writer.grant_catalog(session, target, expires_at=args.expires_at)
        else:
            _serve(writer, session, target)
    except (FilesystemError, OSError, ValueError, sqlite3.Error) as exc:
        logger.error("protected_executor_unavailable type=%s", type(exc).__name__)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
