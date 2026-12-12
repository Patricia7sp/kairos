"""Abertura por descritores e publicação exclusiva de entradas locais."""

from __future__ import annotations

import ctypes
import errno
import os
from contextlib import ExitStack
from pathlib import Path

from kairos_filesystem.contract import FilesystemError


def open_fd(stack: ExitStack, name, flags: int, *, parent: int | None = None, mode=0o600) -> int:
    fd = os.open(name, flags | os.O_NOFOLLOW | os.O_CLOEXEC, mode, dir_fd=parent)
    stack.callback(os.close, fd)
    return fd


def same_entry(parent: int, name: str, fd: int) -> None:
    observed = os.stat(name, dir_fd=parent, follow_symlinks=False)
    opened = os.fstat(fd)
    if (observed.st_dev, observed.st_ino) != (opened.st_dev, opened.st_ino):
        raise FilesystemError(
            "conflict",
            "Entrada alterada durante a operação; arquivos preservados.",
            reason="entry_identity",
        )


def observed_mount_id(fd: int) -> int:
    """Identidade de montagem observada, inclusive em bind mounts de mesmo dev."""
    try:
        # Leitura binária sem buffer: metade do custo da textual, e a revalidação
        # por caminho lê um fdinfo por componente.
        with open(f"/proc/self/fdinfo/{fd}", "rb", buffering=0) as info:
            raw = info.readall()
        values = [
            line[7:].strip()
            for line in raw.decode("ascii").splitlines()
            if line.startswith("mnt_id:")
        ]
        if len(values) != 1 or not values[0].isdigit() or int(values[0]) <= 0:
            raise ValueError
        return int(values[0])
    except (OSError, UnicodeError, ValueError):
        raise FilesystemError(
            "unavailable", "Identidade de montagem indisponível.", reason="mount_identity"
        ) from None


def _identity(fd: int) -> tuple[int, int, int]:
    value = os.fstat(fd)
    return value.st_dev, value.st_ino, observed_mount_id(fd)


_AT_EMPTY_PATH = 0x1000
_AT_HANDLE_FID = 0x200
_MAX_HANDLE_SZ = 128
_HANDLE_UNSUPPORTED = frozenset({errno.EOPNOTSUPP, errno.ENOSYS, errno.EOVERFLOW})


def _name_to_handle_at():
    try:
        function = ctypes.CDLL(None, use_errno=True).name_to_handle_at
    except (AttributeError, OSError):
        return None
    function.argtypes = (
        ctypes.c_int,
        ctypes.c_char_p,
        ctypes.c_void_p,
        ctypes.POINTER(ctypes.c_int),
        ctypes.c_int,
    )
    function.restype = ctypes.c_int
    return function


_HANDLE_FUNCTION = _name_to_handle_at()


def file_handle(fd: int) -> bytes | None:
    """Handle do kernel para o inode de `fd`, que embute a geração do inode.

    Em ext4/xfs/btrfs o handle é inode + `i_generation`, que muda quando o inode
    é reusado; tmpfs usa geração aleatória; no overlay, `AT_HANDLE_FID` devolve
    o handle do inode real. Sem suporte do sistema de arquivos (ou kernel sem a
    syscall), devolve None e a identidade recai em (dev, ino, montagem).
    """
    if _HANDLE_FUNCTION is None:
        return None
    for flags in (_AT_EMPTY_PATH | _AT_HANDLE_FID, _AT_EMPTY_PATH):
        buffer = ctypes.create_string_buffer(8 + _MAX_HANDLE_SZ)
        ctypes.c_uint.from_buffer(buffer).value = _MAX_HANDLE_SZ
        mount = ctypes.c_int()
        if _HANDLE_FUNCTION(fd, b"", buffer, ctypes.byref(mount), flags) == 0:
            size = ctypes.c_uint.from_buffer(buffer).value
            return buffer.raw[: 8 + size]
        number = ctypes.get_errno()
        if number == errno.EINVAL and flags & _AT_HANDLE_FID:
            continue  # kernel anterior a AT_HANDLE_FID
        if number in _HANDLE_UNSUPPORTED:
            return None
        raise FilesystemError(
            "unavailable", "Identidade de inode indisponível.", reason="inode_identity"
        )
    return None


def _path_identity(fd: int) -> tuple:
    """Identidade de um componente sem descritor retido: inclui a geração do inode."""
    return (*_identity(fd), file_handle(fd))


class PathLink:
    """Elo compacto de uma cadeia: caminho absoluto até um diretório retido.

    Só o descritor final fica aberto. Cada componente guarda a identidade
    observada na abertura (dispositivo, inode, montagem e o handle do kernel,
    que carrega a geração do inode: sem o descritor retido, um ancestral
    apagado e recriado pode herdar o mesmo número de inode); a verificação refaz a
    caminhada a partir da âncora, sem seguir symlinks, com no máximo dois
    descritores transitórios. O orçamento de descritores não depende da
    profundidade do caminho, e a prova é a mesma dos elos retidos: o caminho
    atual ainda nomeia, componente a componente, as mesmas entradas na mesma
    montagem, até o descritor retido.
    """

    __slots__ = ("anchor", "fd", "identities", "parts")

    def __init__(self, anchor: str, parts: tuple[str, ...], identities: tuple, fd: int):
        if len(identities) != len(parts) + 1:
            raise FilesystemError("input", "Cadeia de identidades inconsistente.")
        self.anchor = anchor
        self.parts = parts
        self.identities = identities
        self.fd = fd

    def check(self) -> None:
        # identities[-1] veio do próprio fd retido, cuja identidade é imutável:
        # chegar a ela pelo caminho atual prova que o caminho ainda nomeia o fd.
        _walk_identities(self.anchor, self.parts, self.identities)


def _changed():
    raise FilesystemError(
        "conflict",
        "Entrada alterada durante a operação; arquivos preservados.",
        reason="path_identity",
    )


def _walk_identities(anchor: str, parts, identities) -> None:
    fd = os.open(anchor, os.O_PATH | os.O_CLOEXEC)
    try:
        if _path_identity(fd) != identities[0]:
            _changed()
        for part, expected in zip(parts, identities[1:], strict=True):
            child = os.open(part, os.O_PATH | os.O_NOFOLLOW | os.O_CLOEXEC, dir_fd=fd)
            fd, previous = child, fd
            os.close(previous)
            if _path_identity(fd) != expected:
                _changed()
    finally:
        os.close(fd)


def _walk_open(path: Path, *, create: bool, existing: bool) -> PathLink:
    path = Path(path).expanduser().absolute()
    if ".." in path.parts:
        raise FilesystemError("input", "O caminho não pode conter escapes.")
    flags = os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW | os.O_CLOEXEC
    parts = path.parts[1:]
    fd = os.open(path.anchor, flags)
    try:
        identities = [_path_identity(fd)]
        for index, part in enumerate(parts):
            try:
                child = os.open(part, flags, dir_fd=fd)
            except FileNotFoundError:
                if existing:
                    parts = parts[:index]
                    break
                if not create:
                    raise
                _walk_identities(path.anchor, parts[:index], identities)
                try:
                    os.mkdir(part, 0o700, dir_fd=fd)
                    os.fsync(fd)
                except FileExistsError:
                    pass
                child = os.open(part, flags, dir_fd=fd)
            fd, previous = child, fd
            os.close(previous)
            identities.append(_path_identity(fd))
        link = PathLink(path.anchor, tuple(parts), tuple(identities), fd)
        link.check()
    except BaseException:
        os.close(fd)
        raise
    return link


def open_directory(
    stack: ExitStack, path: Path, *, create: bool = False
) -> tuple[int, list[PathLink | tuple[int, str, int]]]:
    """Abre o diretório componente a componente, retendo só o descritor final.

    A cadeia devolvida começa com um `PathLink`; chamadores podem anexar elos
    retidos `(pai, nome, fd)`. Toda verificação passa por `check_chain`.
    """
    link = _walk_open(path, create=create, existing=False)
    stack.callback(os.close, link.fd)
    return link.fd, [link]


def open_existing_directory(stack: ExitStack, path: Path) -> PathLink:
    """Abre o prefixo existente mais profundo de `path`; `link.parts` diz até onde."""
    link = _walk_open(path, create=False, existing=True)
    stack.callback(os.close, link.fd)
    return link


def check_chain(chain) -> None:
    for link in chain:
        if isinstance(link, PathLink):
            link.check()
        else:
            parent, name, fd = link
            same_entry(parent, name, fd)


def attest_chain(chain) -> None:
    """Como `check_chain`, e também a montagem atual de cada elo retido."""
    check_chain(chain)
    for link in chain:
        if isinstance(link, PathLink):
            continue
        parent, name, fd = link
        current = os.open(name, os.O_PATH | os.O_NOFOLLOW | os.O_CLOEXEC, dir_fd=parent)
        try:
            observed = os.fstat(current)
            if (observed.st_dev, observed.st_ino, observed_mount_id(current)) != _identity(fd):
                _changed()
        finally:
            os.close(current)


def chain_descriptors(chain) -> list[int]:
    """Descritores retidos pela cadeia (pais e filhos), sem duplicatas."""
    seen: dict[int, None] = {}
    for link in chain:
        if isinstance(link, PathLink):
            seen[link.fd] = None
        else:
            seen[link[0]] = None
            seen[link[2]] = None
    return list(seen)


def require_sqlite_without_sidecars(parent: int, filename: str) -> None:
    """Uma cópia instalada offline não pode compartilhar journals de outro inode."""
    for suffix in ("-wal", "-shm", "-journal"):
        try:
            os.stat(filename + suffix, dir_fd=parent, follow_symlinks=False)
        except FileNotFoundError:
            continue
        raise FilesystemError("conflict", "SQLite com sidecars no destino da restauração.")


def rename_no_replace(old_parent: int, old_name: str, new_parent: int, new_name: str) -> None:
    try:
        function = ctypes.CDLL(None, use_errno=True).renameat2
    except (AttributeError, OSError):
        raise FilesystemError(
            "unavailable", "Publicação segura indisponível nesta plataforma."
        ) from None
    function.argtypes = (
        ctypes.c_int,
        ctypes.c_char_p,
        ctypes.c_int,
        ctypes.c_char_p,
        ctypes.c_uint,
    )
    function.restype = ctypes.c_int
    if function(old_parent, os.fsencode(old_name), new_parent, os.fsencode(new_name), 1) != 0:
        number = ctypes.get_errno()
        if number in (errno.ENOSYS, errno.EOPNOTSUPP, errno.EINVAL, errno.EXDEV):
            raise FilesystemError(
                "unavailable", "Filesystem não oferece movimento seguro sem substituição."
            )
        if number in (errno.EEXIST, errno.ENOTEMPTY):
            raise FilesystemError(
                "conflict", "O nome está ocupado; ambas as versões foram preservadas."
            )
        raise FilesystemError("io", "Não foi possível mover a entrada com segurança.")
    os.fsync(old_parent)
    os.fsync(new_parent)
