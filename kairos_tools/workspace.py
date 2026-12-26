"""Capacidade de arquivos do turno, ancorada num descritor de diretório.

Links simbólicos e arquivos com múltiplos hard links são recusados. Nenhuma
checagem de caminho substitui a abertura relativa ao descritor autorizado.
"""

from __future__ import annotations

import errno
import os
import stat as stat_module
import threading
from contextlib import closing, contextmanager
from contextvars import ContextVar
from pathlib import Path

from kairos_filesystem.protected_workspaces import (
    INVENTORY_ENV,
    ProtectedWorkspaceInventory,
    load_protected_inventory,
)


class WorkspaceDenied(PermissionError):
    """Erro público sem conteúdo de arquivos nem detalhes do host."""

    def __init__(self) -> None:
        super().__init__("Acesso recusado pelo workspace: use um caminho interno sem links.")


def _denied(reason: str) -> WorkspaceDenied:
    """Registra a negação (correlação do turno ativo) e devolve o erro público.

    Dentro de ``denial_batch`` a negação é só contada e vira um evento agregado
    por motivo ao fim da operação. A emissão nunca levanta; sem contexto de
    segurança ela resulta ``unbound`` e conta como degradação — a negação
    acontece de qualquer forma.
    """
    batch = _batch.get()
    if batch is not None:
        batch[reason] = batch.get(reason, 0) + 1
        return WorkspaceDenied()
    _emit_workspace_denial(reason, 1)
    return WorkspaceDenied()


def _emit_workspace_denial(reason: str, count: int) -> None:
    from kairos_security.events import emit_security_event

    emit_security_event(
        "workspace.denied", result="denied", reason=reason, target_ref="workspace", count=count
    )


_batch: ContextVar[dict[str, int] | None] = ContextVar("kairos_workspace_denials", default=None)


@contextmanager
def denial_batch():
    """Agrega as negações de uma operação (ex.: uma chamada de ferramenta).

    Uma busca que encontra 300 links não é 300 tentativas: vira um evento por
    motivo com ``count``. Lotes aninhados somam no lote externo.
    """
    if _batch.get() is not None:
        yield
        return
    counts: dict[str, int] = {}
    token = _batch.set(counts)
    try:
        yield
    finally:
        _batch.reset(token)
        for reason, count in sorted(counts.items()):
            _emit_workspace_denial(reason, count)


_active: ContextVar[Workspace | None] = ContextVar("kairos_tool_workspace", default=None)
_DIRECTORY = (
    os.O_RDONLY
    | getattr(os, "O_DIRECTORY", 0)
    | getattr(os, "O_NOFOLLOW", 0)
    | getattr(os, "O_CLOEXEC", 0)
)
_WORKSPACE_WRITERS = frozenset({"write_file", "edit_file", "patch"})
_WORKSPACE_TOOLS = _WORKSPACE_WRITERS | frozenset(
    {
        "read_file",
        "list_dir",
        "search_files",
        "web_search",
        "web_extract",
    }
)


#: Arquivos do home que nenhuma ferramenta de arquivo lê, lista ou altera: o texto
#: pessoal e os segredos. O turno pode vir de um canal ou seguir texto de terceiros.
_PRIVATE_HOME_FILES = frozenset(
    {
        "about-me.json",
        "auth.json",
        "chatgpt-account.json",
        "claude-account/.credentials.json",
        "credential-index.json",
        "web-token",
        ".env",
    }
)

#: Pasta do login do Claude Code (`kairos_providers.claude_account`).
_CLAUDE_FOLDER = "claude-account"


def _is_private(path: Path) -> bool:
    """O arquivo privado por qualquer nome: caminho, link simbólico ou hard link."""
    home = Path(os.environ.get("KAIROS_HOME") or Path.home() / ".kairos").expanduser()
    if Path(os.path.realpath(path)).is_relative_to(os.path.realpath(home / _CLAUDE_FOLDER)):
        return True
    private = [home / name for name in _PRIVATE_HOME_FILES]
    if os.path.realpath(path) in {os.path.realpath(item) for item in private}:
        return True
    try:
        observed = os.stat(path)
    except OSError:
        return False
    if not stat_module.S_ISREG(observed.st_mode) or observed.st_nlink == 1:
        return False
    for item in private:
        try:
            if os.path.samestat(observed, os.stat(item)):
                return True
        except OSError:
            continue
    return False


class Workspace:
    def __init__(
        self, root: str | Path, *, inventory: ProtectedWorkspaceInventory | None = None
    ) -> None:
        if not all(hasattr(os, name) for name in ("O_DIRECTORY", "O_NOFOLLOW", "O_CLOEXEC")):
            raise _denied("root_refused")
        if os.open not in os.supports_dir_fd or os.listdir not in os.supports_fd:
            raise _denied("root_refused")
        self._lock = threading.Lock()
        self._inventory = inventory if inventory is not None else load_protected_inventory()
        self.root = Path(os.path.normpath(Path(root).expanduser()))
        if not self.root.is_absolute():
            raise _denied("root_refused")
        self._check_path(self.root)
        descriptor = self._open_directory("/")
        try:
            for component in self.root.parts[1:]:
                child = self._open_directory(component, parent=descriptor)
                os.close(descriptor)
                descriptor = child
        except BaseException:
            os.close(descriptor)
            raise
        self.fd = descriptor

    def _check_path(self, path: Path) -> None:
        if self._inventory is not None and self._inventory.blocks_path(path):
            raise _denied("protected_location")

    def _open_directory(self, name: str, *, parent: int | None = None) -> int:
        fd = os.open(name, _DIRECTORY, dir_fd=parent)
        try:
            if self._inventory is not None and self._inventory.blocks_directory(fd):
                raise _denied("protected_location")
        except BaseException:
            os.close(fd)
            raise
        return fd

    def close(self) -> None:
        with self._lock:
            descriptor, self.fd = self.fd, -1
            if descriptor >= 0:
                os.close(descriptor)

    def path(self, value: str | Path) -> Path:
        requested = Path(value).expanduser()
        if not requested.is_absolute():
            requested = self.root / requested
        normalized = Path(os.path.normpath(requested))
        if not normalized.is_relative_to(self.root):
            raise _denied("outside_root")
        self._check_path(normalized)
        return normalized

    @contextmanager
    def parent(self, value: str | Path, *, create: bool = False):
        parts = self.path(value).relative_to(self.root).parts
        with self._lock:
            if self.fd < 0:
                raise _denied("workspace_closed")
            descriptor = os.dup(self.fd)
        try:
            for component in parts[:-1]:
                if create:
                    try:
                        os.mkdir(component, dir_fd=descriptor)
                    except FileExistsError:
                        pass
                try:
                    child = self._open_directory(component, parent=descriptor)
                except WorkspaceDenied:
                    raise
                except NotADirectoryError:
                    raise _denied("link_or_special_file") from None
                except PermissionError:
                    raise _denied("not_traversable") from None
                os.close(descriptor)
                descriptor = child
            yield descriptor, parts[-1] if parts else "."
        finally:
            os.close(descriptor)

    @contextmanager
    def open(
        self,
        value: str | Path,
        *,
        directory: bool = False,
        write: bool = False,
        create_parents: bool = True,
    ):
        with self.parent(value, create=write and create_parents) as (parent, name):
            flags = _DIRECTORY if directory else os.O_NOFOLLOW | os.O_CLOEXEC | os.O_NONBLOCK
            if not directory:
                flags |= os.O_WRONLY | os.O_CREAT if write else os.O_RDONLY
            try:
                descriptor = os.open(name, flags, 0o666, dir_fd=parent)
            except OSError as exc:
                if exc.errno in {errno.ELOOP, errno.ENOTDIR}:
                    raise _denied("link_or_special_file") from None
                raise
            try:
                observed = os.fstat(descriptor)
                if (
                    directory
                    and self._inventory is not None
                    and self._inventory.blocks_stat(observed)
                ):
                    raise _denied("protected_location")
                if not directory and (
                    not stat_module.S_ISREG(observed.st_mode) or observed.st_nlink != 1
                ):
                    raise _denied("link_or_special_file")
                yield descriptor
            finally:
                os.close(descriptor)

    def stat(self, value: str | Path) -> os.stat_result:
        with self.parent(value) as (parent, name):
            observed = os.stat(name, dir_fd=parent, follow_symlinks=False)
            if stat_module.S_ISLNK(observed.st_mode) or (
                stat_module.S_ISREG(observed.st_mode) and observed.st_nlink != 1
            ):
                raise _denied("link_or_special_file")
            if (
                self._inventory is not None
                and stat_module.S_ISDIR(observed.st_mode)
                and self._inventory.blocks_stat(observed)
            ):
                raise _denied("protected_location")
            return observed


@contextmanager
def workspace_scope(root: str | Path | None):
    workspace = Workspace(root) if root is not None else None
    token = _active.set(workspace)
    try:
        yield workspace
    finally:
        _active.reset(token)
        if workspace is not None:
            workspace.close()


def restricted() -> bool:
    return _active.get() is not None


def tool_allowed(name: str, *, override: bool = False) -> bool:
    if name == "skill_create":
        from kairos_tools.skill_create import skill_creation_available

        return not override and skill_creation_available()
    if name == "skill_view":
        from kairos_tools.skill_view import skill_catalog_available

        return not override and skill_catalog_available()
    if not restricted():
        return not (override and name in _WORKSPACE_WRITERS and INVENTORY_ENV in os.environ)
    return not override and name in _WORKSPACE_TOOLS


def file_path(value: str | Path) -> Path:
    workspace = _active.get()
    return workspace.path(value) if workspace else Path(value).expanduser()


@contextmanager
def _path_workspace(value: str | Path):
    workspace = _active.get()
    if _is_private(workspace.path(value) if workspace else Path(value).expanduser()):
        raise _denied("protected_location")
    if workspace is not None:
        yield workspace, value
        return
    inventory = load_protected_inventory()
    if inventory is None:
        yield None, Path(value)
        return
    with closing(Workspace("/", inventory=inventory)) as anchor:
        yield anchor, Path(value).expanduser().absolute()


def read_text(value: str | Path, *, encoding="utf-8", errors="strict") -> str:
    with _path_workspace(value) as (workspace, path):
        if workspace is None:
            return path.read_text(encoding=encoding, errors=errors)
        with (
            workspace.open(path) as descriptor,
            os.fdopen(os.dup(descriptor), encoding=encoding, errors=errors) as stream,
        ):
            return stream.read()


def write_text(value: str | Path, content: str, *, encoding="utf-8", create_parents=False) -> None:
    with _path_workspace(value) as (workspace, path):
        if workspace is None:
            if create_parents:
                path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(content, encoding=encoding)
            return
        with workspace.open(
            path, write=True, create_parents=create_parents or restricted()
        ) as descriptor:
            os.ftruncate(descriptor, 0)
            with os.fdopen(os.dup(descriptor), "w", encoding=encoding) as stream:
                stream.write(content)


def file_stat(value: str | Path):
    with _path_workspace(value) as (workspace, path):
        if workspace is None:
            return path.stat()
        return workspace.stat(path)


def is_file(value: str | Path) -> bool:
    try:
        return stat_module.S_ISREG(file_stat(value).st_mode)
    except FileNotFoundError:
        return False


def is_dir(value: str | Path) -> bool:
    try:
        return stat_module.S_ISDIR(file_stat(value).st_mode)
    except FileNotFoundError:
        return False


def exists(value: str | Path) -> bool:
    try:
        file_stat(value)
        return True
    except FileNotFoundError:
        return False


def entries(value: str | Path) -> list[Path]:
    with _path_workspace(value) as (workspace, path):
        if workspace is None:
            return list(path.iterdir())
        normalized = workspace.path(path)
        with workspace.open(path, directory=True) as descriptor:
            return [normalized / name for name in os.listdir(descriptor)]


def validate_file(value: str | Path) -> None:
    with _path_workspace(value) as (workspace, path):
        if workspace is not None:
            with workspace.open(path):
                pass
