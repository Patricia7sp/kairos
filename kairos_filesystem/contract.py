"""Contratos de inventário e snapshot de árvores locais."""

from dataclasses import dataclass

MAX_COMPONENT_BYTES = 255


class FilesystemError(Exception):
    """`reason` é um código fixo da verificação que falhou, só para diagnóstico."""

    def __init__(self, kind: str, message: str, *, reason: str | None = None):
        super().__init__(message)
        self.kind = kind
        self.reason = reason


@dataclass(frozen=True)
class TreeLimits:
    total_bytes: int
    file_bytes: int
    entries: int
    depth: int


@dataclass(frozen=True)
class TreeEntry:
    path: str
    kind: str
    mode: int
    size: int
    sha256: str | None
    device: int
    inode: int
    mount_id: int


@dataclass(frozen=True)
class TreeCapture:
    entries: tuple[TreeEntry, ...]
    contents: dict[str, bytes] | None
