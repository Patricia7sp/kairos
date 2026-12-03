"""Executor interno de criação exclusiva; sem entrada no registry legado."""

from __future__ import annotations

import hashlib
import hmac
import json
import os
import re
import sqlite3
import stat
from contextlib import ExitStack, contextmanager
from dataclasses import dataclass, field
from pathlib import Path, PurePosixPath

from kairos_filesystem.contract import FilesystemError
from kairos_filesystem.descriptors import check_chain, open_directory, open_fd, same_entry
from kairos_filesystem.protected_workspaces import load_protected_inventory
from kairos_filesystem.tree import observed_mount_id
from kairos_state.repositories.chat_approvals import (
    ChatApprovalDenied,
    ChatApprovalLedger,
    ProtectedChatTurn,
)

TEMPLATE = "# Anotações\n".encode()
_DIRECTORY = os.O_RDONLY | os.O_DIRECTORY
_CREATE = os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW | os.O_CLOEXEC
_NAME = re.compile(r"[a-zA-Z0-9][a-zA-Z0-9_.-]{0,63}")

_Identity = tuple[int, int, int]


@dataclass(frozen=True, slots=True)
class CreateTarget:
    root: Path = field(repr=False)
    relative: str = field(repr=False)
    directory: _Identity
    parent: _Identity


def _location(relative: str) -> PurePosixPath:
    if not isinstance(relative, str) or len(relative) > 512:
        raise ChatApprovalDenied()
    path = PurePosixPath(relative)
    if str(path) != relative or not path.parts or not all(_NAME.fullmatch(p) for p in path.parts):
        raise ChatApprovalDenied()
    return path


def _directory_identity(fd: int) -> _Identity:
    info = os.fstat(fd)
    if not stat.S_ISDIR(info.st_mode) or info.st_uid != os.geteuid() or info.st_mode & 0o022:
        raise ChatApprovalDenied()
    return info.st_dev, info.st_ino, observed_mount_id(fd)


@contextmanager
def _open_target(root: Path, relative: str):
    path = _location(relative)
    if not root.is_absolute():
        raise ChatApprovalDenied()
    with ExitStack() as stack:
        try:
            inventory = load_protected_inventory()
            current, chain = open_directory(stack, root)
            root_id = _directory_identity(current)
            location = root
            if inventory is not None and not inventory.contains(location, root_id[:2]):
                raise ChatApprovalDenied()
            parent_id = root_id
            for part in path.parts[:-1]:
                child = open_fd(stack, part, _DIRECTORY, parent=current)
                parent_id = _directory_identity(child)
                if parent_id[2] != root_id[2]:
                    raise ChatApprovalDenied()
                location /= part
                if inventory is not None and not inventory.contains(location, parent_id[:2]):
                    raise ChatApprovalDenied()
                chain.append((current, part, child))
                current = child
            check_chain(chain)
        except (OSError, FilesystemError):
            raise ChatApprovalDenied() from None
        yield CreateTarget(root, relative, root_id, parent_id), current, path.name, chain


def _create_file(parent: int, name: str, chain) -> str:
    try:
        check_chain(chain)
    except (OSError, FilesystemError):
        return "not_executed"
    try:
        fd = os.open(name, _CREATE, 0o600, dir_fd=parent)
    except FileExistsError:
        return "not_executed"
    except OSError:
        return "effect_unknown"
    try:
        try:
            created = os.fstat(fd)
            if not stat.S_ISREG(created.st_mode) or created.st_nlink != 1 or created.st_size != 0:
                return "effect_unknown"
            if stat.S_IMODE(created.st_mode) != 0o600 or created.st_uid != os.geteuid():
                return "effect_unknown"
            remaining = memoryview(TEMPLATE)
            while remaining:
                amount = os.write(fd, remaining)
                if amount <= 0:
                    return "effect_unknown"
                remaining = remaining[amount:]
            os.fsync(fd)
            same_entry(parent, name, fd)
            os.fsync(parent)
            check_chain(chain)
            if os.fstat(fd).st_size != len(TEMPLATE):
                return "effect_unknown"
        finally:
            os.close(fd)
    except (OSError, FilesystemError):
        return "effect_unknown"
    return "succeeded"


class ProtectedChatCreate:
    """Capacidade do executor confiável. Provisionar fora dos processos legados."""

    def __init__(self, ledger: ChatApprovalLedger, key: bytes):
        if type(key) is not bytes or len(key) < 32:
            raise ChatApprovalDenied()
        self._ledger = ledger
        self._key = key

    @property
    def ledger(self) -> ChatApprovalLedger:
        return self._ledger

    def _digest(self, domain: bytes, data) -> bytes:
        return hmac.digest(
            self._key,
            domain + b"\0" + json.dumps(data, separators=(",", ":")).encode("ascii"),
            hashlib.sha256,
        )

    def _destination(self, target: CreateTarget) -> bytes:
        return self._digest(
            b"chat-destination-v1",
            (str(target.root), target.relative, target.directory, target.parent),
        )

    def _plan(self, target: CreateTarget) -> bytes:
        return self._digest(b"chat-create-v1", (self._destination(target).hex(), TEMPLATE.hex()))

    def _catalog_destination(self, target: CreateTarget) -> bytes:
        return self._digest(
            b"chat-catalog-v1",
            (str(target.root), target.relative, target.directory[:2], target.parent[:2]),
        )

    def register_catalog(
        self, session: str, target: CreateTarget, project: str, label: str
    ) -> None:
        self._ledger.register_catalog(
            session, self._catalog_destination(target), target.relative, project, label
        )

    def grant_catalog(self, session: str, target: CreateTarget, *, expires_at: float) -> None:
        self._ledger.grant_catalog(
            session,
            self._catalog_destination(target),
            self._destination(target),
            expires_at=expires_at,
        )

    def verify_catalog(self, session: str, target: CreateTarget, generation: str) -> None:
        self._ledger.verify_catalog(session, self._catalog_destination(target), generation)

    def observe(self, root: Path, relative: str) -> CreateTarget:
        """Observa o destino no namespace do executor, sem alterar a autoridade."""
        with _open_target(root, relative) as (target, _, _, _):
            return target

    def register(
        self, session: str, root: Path, relative: str, *, expires_at: float
    ) -> CreateTarget:
        """Entrada privada da administração, nunca dados do Chat ou da interface."""
        with _open_target(root, relative) as (target, _, _, _):
            self._ledger.grant(session, self._destination(target), expires_at=expires_at)
        return target

    def prepare(self, turn: ProtectedChatTurn, target: CreateTarget, content: bytes):
        if type(content) is not bytes or content != TEMPLATE:
            raise ChatApprovalDenied()
        with _open_target(target.root, target.relative) as (observed, parent, name, _):
            if observed != target:
                raise ChatApprovalDenied()
            try:
                os.stat(name, dir_fd=parent, follow_symlinks=False)
            except FileNotFoundError:
                pass
            except OSError:
                raise ChatApprovalDenied() from None
            else:
                raise ChatApprovalDenied()
            return self._ledger.propose(turn, self._destination(target), self._plan(target))

    def execute(self, turn: ProtectedChatTurn, request: str, target: CreateTarget) -> str:
        with _open_target(target.root, target.relative) as (observed, parent, name, chain):
            if observed != target:
                raise ChatApprovalDenied()
            self._ledger.claim(
                turn, request, target=self._destination(target), plan=self._plan(target)
            )
            state = _create_file(parent, name, chain)
            try:
                self._ledger.finish(turn, request, state)
            except (ChatApprovalDenied, OSError, sqlite3.Error):
                return "effect_unknown"
            return state
