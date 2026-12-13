"""Contratos de inventário e snapshot de árvores locais."""

import re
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


@dataclass(frozen=True, eq=False)
class TreeEntry:
    """Uma entrada da prova; `handle` (hex) é o handle do kernel com a geração do inode.

    Sem descritor preso, o número de inode se repete quando a árvore é apagada e
    recriada no mesmo lugar; o handle não. É None onde a geração não é confiável
    (ver D-FS.FD1) e nas provas gravadas antes dele: aí a comparação recai em
    (dispositivo, inode), como antes.
    """

    path: str
    kind: str
    mode: int
    size: int
    sha256: str | None
    device: int
    inode: int
    mount_id: int
    handle: str | None = None

    def _base(self):
        return (
            self.path,
            self.kind,
            self.mode,
            self.size,
            self.sha256,
            self.device,
            self.inode,
            self.mount_id,
        )

    def __eq__(self, other):
        if not isinstance(other, TreeEntry):
            return NotImplemented
        return self._base() == other._base() and same_handle(self.handle, other.handle)

    def __hash__(self):
        return hash(self._base())


# Cabeçalho de 8 bytes (tamanho e tipo) e de 1 a 128 bytes de handle, em hex.
_HANDLE_HEX = re.compile(r"(?:[0-9a-f]{2}){9,136}")


def valid_handle(value) -> bool:
    return value is None or (type(value) is str and _HANDLE_HEX.fullmatch(value) is not None)


ENTRY_FIELDS = frozenset(
    ("path", "kind", "mode", "size", "sha256", "device", "inode", "mount_id", "handle")
)


def entry_dict(entry: TreeEntry, *, handles: bool = True) -> dict:
    """Forma persistida: sem `handle` quando ausente, idêntica à das provas antigas.

    `handles=False` grava o formato anterior mesmo com handle (ledger que ainda
    não declara suporte a ele; ver D-FS.FD2).
    """
    value = {
        "path": entry.path,
        "kind": entry.kind,
        "mode": entry.mode,
        "size": entry.size,
        "sha256": entry.sha256,
        "device": entry.device,
        "inode": entry.inode,
        "mount_id": entry.mount_id,
    }
    if handles and entry.handle is not None:
        value["handle"] = entry.handle
    return value


def persisted_dict_factory(*, handles: bool = True):
    """`dict_factory` de `asdict` que aplica `entry_dict` às entradas aninhadas."""

    def factory(pairs):
        value = dict(pairs)
        if set(value) == ENTRY_FIELDS and (not handles or value["handle"] is None):
            del value["handle"]
        # InstallationProof: o handle da raiz vem dos registros, nunca é gravado.
        value.pop("root_handle", None)
        return value

    return factory


def same_handle(first: str | None, second: str | None) -> bool:
    """Handles divergentes provam inodes distintos; a falta de um não prova nada."""
    return first is None or second is None or first == second


@dataclass(frozen=True)
class TreeCapture:
    entries: tuple[TreeEntry, ...]
    contents: dict[str, bytes] | None
