"""Projeção de bloqueio de diretórios protegidos, instalada pela operação."""

from __future__ import annotations

import json
import os
import stat
from contextlib import ExitStack
from dataclasses import dataclass
from pathlib import Path

from kairos_filesystem.contract import FilesystemError
from kairos_filesystem.descriptors import check_chain, open_directory, open_fd, same_entry

INVENTORY_ENV = "KAIROS_PROTECTED_WORKSPACE_INVENTORY"
_MAX_BYTES = 64 * 1024
DirectoryIdentity = tuple[int, int]


class ProtectedInventoryUnavailable(PermissionError):
    def __init__(self) -> None:
        super().__init__("Inventário dos workspaces protegidos indisponível.")


@dataclass(frozen=True, slots=True)
class ProtectedWorkspaceInventory:
    entries: frozenset[tuple[Path, DirectoryIdentity]]

    def contains(self, path: Path, identity: DirectoryIdentity) -> bool:
        return (path, identity) in self.entries

    def blocks_path(self, path: Path) -> bool:
        return any(path.is_relative_to(directory) for directory, _ in self.entries)

    def blocks_directory(self, fd: int) -> bool:
        return self.blocks_stat(os.fstat(fd))

    def blocks_stat(self, observed: os.stat_result) -> bool:
        identity = (observed.st_dev, observed.st_ino)
        return any(identity == protected for _, protected in self.entries)


def _canonical(value: str) -> Path:
    path = Path(value)
    if (
        path.anchor != "/"
        or path == Path("/")
        or str(path) != value
        or ".." in path.parts
        or "\x00" in value
    ):
        raise ValueError
    return path


def _unique(pairs):
    result = dict(pairs)
    if len(result) != len(pairs):
        raise ValueError
    return result


def _directory(entry) -> tuple[Path, DirectoryIdentity]:
    if not isinstance(entry, dict) or entry.keys() != {"path", "device", "inode"}:
        raise ValueError
    device, inode = entry["device"], entry["inode"]
    if type(device) is not int or device < 0 or type(inode) is not int or inode <= 0:
        raise ValueError
    return _canonical(entry["path"]), (device, inode)


def _decode(raw: bytes) -> ProtectedWorkspaceInventory:
    document = json.loads(raw, object_pairs_hook=_unique)
    if not isinstance(document, dict) or document.keys() != {"version", "directories"}:
        raise ValueError
    if type(document["version"]) is not int or document["version"] != 1:
        raise ValueError
    directories = document["directories"]
    if not isinstance(directories, list):
        raise ValueError
    entries = frozenset(_directory(item) for item in directories)
    if len({path for path, _ in entries}) != len(directories):
        raise ValueError
    return ProtectedWorkspaceInventory(entries)


def _read(path: Path) -> bytes:
    with ExitStack() as stack:
        parent, chain = open_directory(stack, path.parent)
        fd = open_fd(stack, path.name, os.O_RDONLY | os.O_NONBLOCK, parent=parent)
        observed = os.fstat(fd)
        if (
            not stat.S_ISREG(observed.st_mode)
            or observed.st_nlink != 1
            or observed.st_mode & 0o022
            or not os.fstatvfs(fd).f_flag & os.ST_RDONLY
        ):
            raise ProtectedInventoryUnavailable()
        with os.fdopen(os.dup(fd), "rb") as source:
            raw = source.read(_MAX_BYTES + 1)
        same_entry(parent, path.name, fd)
        check_chain(chain)
        if len(raw) > _MAX_BYTES:
            raise ProtectedInventoryUnavailable()
        return raw


def load_protected_inventory() -> ProtectedWorkspaceInventory | None:
    configured = os.environ.get(INVENTORY_ENV)
    if configured is None:
        return None
    try:
        return _decode(_read(_canonical(configured)))
    except (OSError, FilesystemError, ValueError, TypeError, AttributeError, RecursionError):
        raise ProtectedInventoryUnavailable() from None
