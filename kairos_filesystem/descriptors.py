"""Abertura por descritores e publicação exclusiva de entradas locais."""

from __future__ import annotations

import ctypes
import errno
import os
import threading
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
# Sem suporte do sistema de arquivos ou do kernel: recai na identidade sem geração.
# EOVERFLOW com o buffer no tamanho máximo do kernel é anomalia e recusa.
_HANDLE_UNSUPPORTED = frozenset({errno.EOPNOTSUPP, errno.ENOSYS})
# Sistemas de arquivos cujo handle traz uma geração renovada a cada inode novo:
# ext2/3/4, xfs, btrfs e tmpfs. Overlay devolve handle com geração zero (o mesmo
# handle depois de apagar e recriar), e o que não está aqui não é presumido.
_GENERATION_FILESYSTEMS = frozenset({0xEF53, 0x58465342, 0x9123683E, 0x01021994})


def _libc_function(name, argtypes):
    try:
        function = getattr(ctypes.CDLL(None, use_errno=True), name)
    except (AttributeError, OSError):
        return None
    function.argtypes = argtypes
    function.restype = ctypes.c_int
    return function


_HANDLE_FUNCTION = _libc_function(
    "name_to_handle_at",
    (ctypes.c_int, ctypes.c_char_p, ctypes.c_void_p, ctypes.POINTER(ctypes.c_int), ctypes.c_int),
)
_FSTATFS_FUNCTION = _libc_function("fstatfs", (ctypes.c_int, ctypes.c_void_p))


def file_handle(fd: int) -> tuple[bytes, int] | None:
    """Handle do kernel para o inode de `fd` (tipo, tamanho e bytes) e a montagem.

    A montagem é o mesmo `mnt_id` do fdinfo, sem abrir /proc. Sem suporte do
    sistema de arquivos (ou kernel sem a syscall), devolve None; outros erros
    recusam.
    """
    if _HANDLE_FUNCTION is None:
        return None
    for flags in (_AT_EMPTY_PATH | _AT_HANDLE_FID, _AT_EMPTY_PATH):
        buffer = ctypes.create_string_buffer(8 + _MAX_HANDLE_SZ)
        ctypes.c_uint.from_buffer(buffer).value = _MAX_HANDLE_SZ
        mount = ctypes.c_int()
        if _HANDLE_FUNCTION(fd, b"", buffer, ctypes.byref(mount), flags) == 0:
            size = ctypes.c_uint.from_buffer(buffer).value
            if not 0 < size <= _MAX_HANDLE_SZ or mount.value <= 0:
                break
            return buffer.raw[: 8 + size], mount.value
        number = ctypes.get_errno()
        if number == errno.EINVAL and flags & _AT_HANDLE_FID:
            continue  # kernel anterior a AT_HANDLE_FID
        if number in _HANDLE_UNSUPPORTED:
            return None
        break
    raise FilesystemError(
        "unavailable", "Identidade de inode indisponível.", reason="inode_identity"
    )


def _filesystem_type(fd: int) -> int | None:
    if _FSTATFS_FUNCTION is None:
        return None
    buffer = ctypes.create_string_buffer(256)
    if _FSTATFS_FUNCTION(fd, buffer) != 0:
        return None
    return ctypes.c_long.from_buffer(buffer).value


def trusted_handle(fd: int) -> tuple[bytes, int] | None:
    """Handle e montagem de `fd` quando o handle carrega uma geração renovada.

    None quando o sistema de arquivos não renova a geração (overlay, desconhecido)
    ou não tem handle: aí o número de inode sozinho pode se repetir.
    """
    handle = file_handle(fd)
    if handle is not None and _filesystem_type(fd) in _GENERATION_FILESYSTEMS:
        return handle
    return None


def _component(fd: int) -> tuple[tuple, bool]:
    """Identidade de um componente e se ele precisa ficar retido.

    Com geração confiável, (dev, ino, montagem, handle) distingue um inode
    reusado e o componente não precisa de descritor. Sem ela (overlay, sem
    handle, sistema de arquivos desconhecido), o descritor fica retido: o inode
    preso não pode ser reusado, e (dev, ino, montagem) volta a bastar.
    """
    value = os.fstat(fd)
    handle = trusted_handle(fd)
    if handle is not None:
        data, mount = handle
        return (value.st_dev, value.st_ino, mount, data), False
    return (value.st_dev, value.st_ino, observed_mount_id(fd), None), True


# Um descritor basta para manter um inode alocado. Cadeias que atravessam os
# mesmos ancestrais sem geração confiável dividem a retenção, e o custo fica em
# um descritor por inode distinto, não por cadeia.
_RETAINED_LOCK = threading.Lock()
_RETAINED: dict[tuple, list[int]] = {}


def _retain(fd: int) -> tuple:
    """Assume `fd`: guarda-o no conjunto retido ou o fecha se o inode já está preso.

    A chave é (dev, ino) e, quando o sistema de arquivos oferece, o handle bruto
    (mesmo sem geração confiável): em FUSE que não garante números de inode
    únicos, handles distintos impedem que um inode alheio seja dado como preso.
    Assumir é incondicional: se não der para identificar o fd, ele é fechado.
    """
    try:
        value = os.fstat(fd)
        handle = file_handle(fd)
    except BaseException:
        os.close(fd)
        raise
    key = value.st_dev, value.st_ino, None if handle is None else handle[0]
    with _RETAINED_LOCK:
        entry = _RETAINED.get(key)
        if entry is None:
            _RETAINED[key] = [fd, 1]
            return key
        entry[1] += 1
    os.close(fd)
    return key


def _release(key: tuple) -> None:
    with _RETAINED_LOCK:
        entry = _RETAINED[key]
        entry[1] -= 1
        if entry[1]:
            return
        del _RETAINED[key]
    os.close(entry[0])


class PathLink:
    """Elo compacto de uma cadeia: caminho absoluto até um diretório retido.

    Cada componente guarda a identidade observada na abertura; a verificação
    refaz a caminhada a partir da âncora, sem seguir symlinks, com no máximo dois
    descritores transitórios, e prova que o caminho atual ainda nomeia,
    componente a componente, as mesmas entradas na mesma montagem, até o
    descritor final. Ficam abertos o final e os componentes sem geração de inode
    confiável (`retained`); os demais são reconhecidos pelo handle do kernel.
    Ver D-FS.FD1.
    """

    __slots__ = ("_closed", "anchor", "fd", "identities", "parts", "retained")

    def __init__(
        self,
        anchor: str,
        parts: tuple[str, ...],
        identities: tuple,
        fd: int,
        retained: tuple[tuple, ...] = (),
    ):
        if len(identities) != len(parts) + 1:
            raise FilesystemError("input", "Cadeia de identidades inconsistente.")
        self.anchor = anchor
        self.parts = parts
        self.identities = identities
        self.fd = fd
        self.retained = retained
        self._closed = False

    def close(self) -> None:
        """Solta o que esta cadeia reteve, uma única vez: repetir não toca em outras."""
        with _RETAINED_LOCK:
            if self._closed:
                return
            self._closed = True
        try:
            os.close(self.fd)
        finally:
            for key in self.retained:
                _release(key)

    def check(self) -> None:
        # identities[-1] veio do próprio fd final, cuja identidade é imutável:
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
        if _component(fd)[0] != identities[0]:
            _changed()
        for part, expected in zip(parts, identities[1:], strict=True):
            child = os.open(part, os.O_PATH | os.O_NOFOLLOW | os.O_CLOEXEC, dir_fd=fd)
            fd, previous = child, fd
            os.close(previous)
            if _component(fd)[0] != expected:
                _changed()
    finally:
        os.close(fd)


def _walk_open(path: Path, *, create: bool, existing: bool) -> PathLink:
    path = Path(path).expanduser().absolute()
    if ".." in path.parts:
        raise FilesystemError("input", "O caminho não pode conter escapes.")
    flags = os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW | os.O_CLOEXEC
    parts = path.parts[1:]
    retained: list[tuple] = []
    fd = os.open(path.anchor, flags)
    try:
        identity, retain = _component(fd)
        identities = [identity]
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
            previous, fd = fd, child
            if retain:
                retained.append(_retain(previous))
            else:
                os.close(previous)
            identity, retain = _component(fd)
            identities.append(identity)
        link = PathLink(path.anchor, tuple(parts), tuple(identities), fd, tuple(retained))
        link.check()
    except BaseException:
        os.close(fd)
        for key in retained:
            _release(key)
        raise
    return link


def _register(stack: ExitStack, link: PathLink) -> PathLink:
    stack.callback(link.close)
    return link


def open_directory(
    stack: ExitStack, path: Path, *, create: bool = False
) -> tuple[int, list[PathLink | tuple[int, str, int]]]:
    """Abre o diretório componente a componente, retendo o final e os sem geração.

    A cadeia devolvida começa com um `PathLink`; chamadores podem anexar elos
    retidos `(pai, nome, fd)`. Toda verificação passa por `check_chain`.
    """
    link = _register(stack, _walk_open(path, create=create, existing=False))
    return link.fd, [link]


def open_existing_directory(stack: ExitStack, path: Path) -> PathLink:
    """Abre o prefixo existente mais profundo de `path`; `link.parts` diz até onde."""
    return _register(stack, _walk_open(path, create=False, existing=True))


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
