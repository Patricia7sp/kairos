"""Captura de uma exportação exata; o consumidor recebe somente a cópia privada."""

from __future__ import annotations

import hashlib
import json
import logging
import math
import os
import queue
import re
import secrets
import sqlite3
import uuid
from collections.abc import Mapping
from contextlib import ExitStack, contextmanager
from dataclasses import dataclass, field
from pathlib import Path
from types import MappingProxyType

from kairos_filesystem.contract import FilesystemError, TreeEntry, TreeLimits
from kairos_filesystem.descriptors import open_directory, open_fd
from kairos_filesystem.tree import capture_authorized_root, observed_mount_id, validate_capture
from kairos_runtime.projects import read_export_manifest
from kairos_runtime.reviews import fingerprint_files, safe_path
from kairos_tools.audit_store import (
    AuthorityDenied,
    AuthorityNotMigrated,
    AuthorityStore,
    Clock,
    boot_id,
    delegations_enabled,
    require,
)

_LOG = logging.getLogger(__name__)
LIMITS = TreeLimits(32 << 20, 4 << 20, 4096, 32)
DIRECTORY = os.O_DIRECTORY | os.O_RDONLY
READ_SNAPSHOT = "read_snapshot"
APPROVE_EXCEPTION = "approve_audit_exception"
REVOKE_EXCEPTION = "revoke_audit_exception"
VIEW_ASSISTANT_PROJECT = "view_assistant_project"
BIND_RUNTIME_PROJECT = "bind_runtime_project"
#: Concessão administrativa ancestral da coleta delegada do perfil
#: ``snapshot_static``. Não captura nada sozinha: só autoriza emitir o grant
#: delegado de uma tarefa, distinto do grant de captura Web (``read_snapshot``).
DELEGATE_SNAPSHOT_AUDIT = "delegate_snapshot_audit"
#: Único adaptador interno que recebe grant delegado nesta entrega.
AUDIT_COLLECTOR_ADAPTER = "audit_collector"
_DELEGATED = re.compile(r"dg_[a-f0-9]{64}")
_GRANT = re.compile(r"gr_[a-f0-9]{64}")
WEB_PROJECT_OPERATOR = "web:operador"


def configured_project_authority() -> AuditAuthority | None:
    value = os.environ.get("KAIROS_PROJECT_AUTHORITY_HOME")
    return AuditAuthority(Path(value)) if value and Path(value).is_absolute() else None


def _manifest_data(catalog_fd, version_fd, revision):
    for fd in (catalog_fd, version_fd):
        s = os.fstat(fd)
        require(s.st_uid in (0, os.geteuid()) and not s.st_mode & 0o022)
    return read_export_manifest(version_fd, revision, trusted_owner=True)


def _manifest(catalog_fd, version_fd, revision):
    return _manifest_data(catalog_fd, version_fd, revision)["baseline_fingerprint"]


@dataclass(frozen=True, slots=True)
class Snapshot:
    project: str
    revision: str
    fingerprint: str
    entries: tuple[TreeEntry, ...] = field(repr=False)
    contents: Mapping[str, bytes] = field(repr=False)
    export_identity: str = field(repr=False, default="")


@dataclass(frozen=True, slots=True)
class SnapshotAccess:
    export_identity: str
    fingerprint: str
    policy_epoch: int


def scope_digest(scope: SnapshotAccess) -> str:
    """Digest do escopo efetivo: exportação atestada, conteúdo e geração da política."""
    binding = (scope.export_identity, scope.fingerprint, scope.policy_epoch)
    return hashlib.sha256(json.dumps(binding).encode("ascii")).hexdigest()


_digest_of = scope_digest  # o parâmetro homônimo de ``issue_delegated`` sombreia o nome


@dataclass(frozen=True, slots=True)
class DelegationAncestor:
    """Grant ancestral vigente; a geração é a época da política da autoridade."""

    ref: str = field(repr=False)
    generation: str
    expires: float
    scope: SnapshotAccess


@dataclass(frozen=True, slots=True)
class RuntimeProject:
    principal: str
    project: str
    revision: str
    cwd: str = field(repr=False)
    device: int
    inode: int
    export_identity: str = field(repr=False)
    grant_ref: str | None = field(repr=False, compare=False, default=None)


def _identity(fd):
    s = os.fstat(fd)
    return f"{boot_id()}:{os.stat('/proc/self/ns/mnt').st_ino}:{s.st_dev}:{s.st_ino}:{observed_mount_id(fd)}"


def _attest_chain(chain):
    for parent, name, retained in chain:
        with ExitStack() as stack:
            current = open_fd(stack, name, os.O_PATH, parent=parent)
            a, b = os.fstat(retained), os.fstat(current)
            require(
                (a.st_dev, a.st_ino, observed_mount_id(retained))
                == (b.st_dev, b.st_ino, observed_mount_id(current))
            )


@contextmanager
def _export(path, revision):
    require(re.fullmatch(r"(?:[a-f0-9]{40}|[a-f0-9]{64})", revision))
    with ExitStack() as stack:
        catalog, chain = open_directory(stack, path)
        version = open_fd(stack, revision, DIRECTORY, parent=catalog)
        root = open_fd(stack, "workspace", DIRECTORY, parent=version)
        chain.extend([(catalog, revision, version), (version, "workspace", root)])
        yield catalog, version, root, chain


def current_grants(db, now, principal, project, revision, *, action, ref=None):
    require(
        isinstance(project, str) and bool(project) and isinstance(revision, str) and bool(revision)
    )
    return _scope_grants(db, now, principal, project, revision, action=action, ref=ref)


def _scope_grants(db, now, principal, project, revision, *, action, ref=None):
    rows = db.execute(
        """SELECT g.*,p.catalog,p.catalog_identity,e.root_identity,e.fingerprint
        FROM grants g JOIN policy ON policy.singleton=1 AND g.epoch=policy.epoch
        JOIN projects p ON p.id=g.project JOIN exports e ON e.project=p.id AND e.revision=g.revision
        WHERE g.principal=? AND g.project=COALESCE(?,g.project)
        AND g.revision=COALESCE(?,g.revision) AND g.action=?
        AND g.revoked=0 AND g.boot_id=? AND g.issued<=? AND g.expires>? AND (? IS NULL OR g.id=?)
        ORDER BY g.expires DESC,g.id""",
        (principal, project, revision, action, now.generation, now.utc, now.utc, ref, ref),
    )
    return (
        row
        for row in rows
        if now.within(
            row["boot_id"],
            row["issued"],
            row["issued_boot_ns"],
            row["expires"],
            row["deadline"],
        )
    )


def _has_delegations(db) -> bool:
    return delegations_enabled(db)


def _delegated_grant(db, now, principal, project, revision, *, ref, allow_closed=False):
    """Grant delegado vigente só com o ancestral vigente, na mesma geração e escopo.

    Um grant fechado com o término da tarefa não captura mais; ``allow_closed``
    serve só à conferência da entrega do resultado já gravado.
    """
    if not _has_delegations(db):
        return None
    row = db.execute(
        """SELECT d.*,a.issued AS a_issued,a.issued_boot_ns AS a_issued_boot_ns,
            a.expires AS a_expires,a.deadline AS a_deadline,a.boot_id AS a_boot_id,
            p.catalog,p.catalog_identity,e.root_identity,e.fingerprint
        FROM delegated_grants d JOIN policy ON policy.singleton=1 AND d.epoch=policy.epoch
        JOIN grants a ON a.id=d.ancestor AND a.action=? AND a.principal=d.principal
            AND a.project=d.project AND a.revision=d.revision AND a.epoch=d.epoch AND a.revoked=0
        JOIN projects p ON p.id=d.project JOIN exports e ON e.project=p.id AND e.revision=d.revision
        WHERE d.id=? AND d.principal=? AND d.project=? AND d.revision=? AND d.action=?
            AND d.adapter=? AND d.revoked=0 AND (d.closed=0 OR ?)""",
        (
            DELEGATE_SNAPSHOT_AUDIT,
            ref,
            principal,
            project,
            revision,
            READ_SNAPSHOT,
            AUDIT_COLLECTOR_ADAPTER,
            int(allow_closed),
        ),
    ).fetchone()
    if row is None or not (
        now.within(
            row["boot_id"], row["issued"], row["issued_boot_ns"], row["expires"], row["deadline"]
        )
        and now.within(
            row["a_boot_id"],
            row["a_issued"],
            row["a_issued_boot_ns"],
            row["a_expires"],
            row["a_deadline"],
        )
    ):
        return None
    current = SnapshotAccess(row["root_identity"], row["fingerprint"], row["epoch"])
    return row if scope_digest(current) == row["scope_digest"] else None


class AuditAuthority(AuthorityStore):
    def register(self, catalog: Path, revision: str) -> str:
        require(catalog.is_absolute() and ".." not in catalog.parts)
        with (
            self.connection(write=True) as db,
            _export(catalog, revision) as (cat, ver, root, chain),
        ):
            ci, ri = _identity(cat), _identity(root)
            fp = _manifest(cat, ver, revision)
            _attest_chain(chain)
            old = db.execute(
                "SELECT id,catalog_identity FROM projects WHERE catalog=?", (str(catalog),)
            ).fetchone()
            if old:
                project = old["id"]
                require(old["catalog_identity"] == ci)
            else:
                project = str(uuid.uuid4())
                db.execute("INSERT INTO projects VALUES(?,?,?)", (project, str(catalog), ci))
            db.execute("INSERT INTO exports VALUES(?,?,?,?)", (project, revision, ri, fp))
            return project

    def grant(
        self,
        principal: str,
        project: str,
        revision: str,
        *,
        expires: int,
        action: str = READ_SNAPSHOT,
    ) -> str:
        with self.connection(write=True) as db:
            now = Clock.read()
            require(
                principal
                and type(expires) is int
                and now.utc < expires < 2**33
                and action
                in (
                    READ_SNAPSHOT,
                    APPROVE_EXCEPTION,
                    REVOKE_EXCEPTION,
                    VIEW_ASSISTANT_PROJECT,
                    BIND_RUNTIME_PROJECT,
                    DELEGATE_SNAPSHOT_AUDIT,
                )
            )
            ref = "gr_" + secrets.token_hex(32)
            db.execute(
                """INSERT INTO grants (id,principal,project,revision,action,epoch,expires,issued,deadline,boot_id,issued_boot_ns)
                SELECT ?,?,?,?,?,epoch,?,?,?,?,? FROM policy WHERE singleton=1""",
                (
                    ref,
                    principal,
                    project,
                    revision,
                    action,
                    expires,
                    now.utc,
                    now.deadline(expires),
                    now.generation,
                    now.boot_ns,
                ),
            )
            require(db.execute("SELECT changes()").fetchone()[0] == 1)
            return ref

    def revoke(self, ref: str):
        with self.connection(write=True) as db:
            if type(ref) is str and _DELEGATED.fullmatch(ref):
                require(_has_delegations(db))
                table = "delegated_grants"
            else:
                table = "grants"
            require(db.execute(f"UPDATE {table} SET revoked=1 WHERE id=?", (ref,)).rowcount == 1)  # noqa: S608 - nome de tabela fixo, escolhido acima

    def invalidate_policy(self):
        with self.connection(write=True) as db:
            require(db.execute("UPDATE policy SET epoch=epoch+1 WHERE singleton=1").rowcount == 1)

    def generation(self) -> str:
        """Geração vigente da autoridade: a época da política."""
        with self.connection() as db:
            return str(db.execute("SELECT epoch FROM policy WHERE singleton=1").fetchone()[0])

    def delegation_available(self) -> bool:
        """Estado operacional: ``False`` numa autoridade v2, que recusa delegar."""
        with self.connection() as db:
            return delegations_enabled(db)

    @contextmanager
    def delegation_ancestor(self, principal, project, revision, ref):
        """Concessão administrativa vigente para delegar a coleta da exportação atestada."""
        require(type(ref) is str and _GRANT.fullmatch(ref))
        with self.connection() as db:
            if not delegations_enabled(db):
                _LOG.warning(
                    "Autoridade sem migração para grants delegados",
                    extra={"authority_state": "delegation_unavailable"},
                )
                raise AuthorityNotMigrated()
            row = next(
                current_grants(
                    db,
                    Clock.read(),
                    principal,
                    project,
                    revision,
                    action=DELEGATE_SNAPSHOT_AUDIT,
                    ref=ref,
                ),
                None,
            )
            require(row is not None)
            self.require_active_audit_state(db)
            _granted_export(row)
            yield DelegationAncestor(
                ref,
                str(row["epoch"]),
                float(row["expires"]),
                SnapshotAccess(row["root_identity"], row["fingerprint"], row["epoch"]),
            )

    def issue_delegated(
        self,
        *,
        task_id: str,
        adapter: str,
        action: str,
        principal: str,
        project: str,
        revision: str,
        scope_digest: str,
        effective_digest: str,
        ancestor: str,
        deadline: float,
    ) -> str:
        """Grant próprio da tarefa, único por (tarefa, adaptador, ação).

        A repetição devolve o mesmo grant com o mesmo prazo, desde que o ancestral
        continue vigente e o vínculo seja idêntico; qualquer divergência é recusa.
        """
        require(
            type(task_id) is str
            and 0 < len(task_id) <= 128
            and (adapter, action) == (AUDIT_COLLECTOR_ADAPTER, READ_SNAPSHOT)
            and all(
                type(value) is str and re.fullmatch(r"[a-f0-9]{64}", value)
                for value in (scope_digest, effective_digest)
            )
            and type(deadline) in (int, float)
            and math.isfinite(deadline)
        )
        with self.connection(write=True) as db:
            now = Clock.read()
            row = next(
                current_grants(
                    db,
                    now,
                    principal,
                    project,
                    revision,
                    action=DELEGATE_SNAPSHOT_AUDIT,
                    ref=ancestor,
                ),
                None,
            )
            require(row is not None)
            self.require_active_audit_state(db)
            current = SnapshotAccess(row["root_identity"], row["fingerprint"], row["epoch"])
            require(_digest_of(current) == scope_digest)
            require(_has_delegations(db))
            binding = (
                principal,
                project,
                revision,
                scope_digest,
                effective_digest,
                ancestor,
                row["epoch"],
                deadline,
            )
            existing = db.execute(
                """SELECT id,principal,project,revision,scope_digest,effective_digest,ancestor,epoch,
                expires,revoked
                FROM delegated_grants WHERE task_id=? AND adapter=? AND action=?""",
                (task_id, adapter, action),
            ).fetchone()
            if existing is not None:
                require(
                    tuple(existing)[1:9] == binding
                    and not existing["revoked"]
                    and _delegated_grant(db, now, principal, project, revision, ref=existing["id"])
                    is not None
                )
                return existing["id"]
            require(now.utc < deadline <= row["expires"])
            ref = "dg_" + secrets.token_hex(32)
            db.execute(
                """INSERT INTO delegated_grants (id,task_id,adapter,action,principal,project,revision,
                scope_digest,effective_digest,ancestor,epoch,issued,issued_boot_ns,boot_id,expires,
                deadline) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
                (
                    ref,
                    task_id,
                    adapter,
                    action,
                    *binding[:7],
                    now.utc,
                    now.boot_ns,
                    now.generation,
                    deadline,
                    now.deadline(deadline),
                ),
            )
            return ref

    def delegated_current(self, *, task_id, principal, project, revision) -> bool:
        """Há grant delegado vigente da tarefa: existe, não revogado, na geração e no prazo."""
        with self.connection() as db:
            if not _has_delegations(db):
                return False
            row = db.execute(
                "SELECT id FROM delegated_grants WHERE task_id=? AND adapter=? AND action=?",
                (task_id, AUDIT_COLLECTOR_ADAPTER, READ_SNAPSHOT),
            ).fetchone()
            if row is None:
                return False
            current = _delegated_grant(
                db, Clock.read(), principal, project, revision, ref=row["id"], allow_closed=True
            )
            return current is not None and current["task_id"] == task_id

    def close_delegated(self, *, task_id, principal, project, revision, scope=None) -> None:
        """Fecha o grant da tarefa antes do registro terminal da coleta.

        Com ``scope``, a mesma transação revalida o grant vigente e o escopo
        (entrega do resultado); sem ele, o fechamento é incondicional (falha,
        cancelamento, interrupção). Sem grant emitido, não há o que fechar.
        """
        with self.connection(write=True) as db:
            if not _has_delegations(db):
                require(scope is None)
                return
            row = db.execute(
                "SELECT id FROM delegated_grants WHERE task_id=? AND adapter=? AND action=?",
                (task_id, AUDIT_COLLECTOR_ADAPTER, READ_SNAPSHOT),
            ).fetchone()
            if scope is not None:
                require(row is not None)
                current = _delegated_grant(
                    db, Clock.read(), principal, project, revision, ref=row["id"]
                )
                require(
                    current is not None
                    and current["task_id"] == task_id
                    and SnapshotAccess(
                        current["root_identity"], current["fingerprint"], current["epoch"]
                    )
                    == scope
                )
            if row is not None:
                db.execute("UPDATE delegated_grants SET closed=1 WHERE id=?", (row["id"],))

    def retire(self, project: str):
        """Retira o cadastro e seus grants; recadastro no mesmo catálogo recebe outro UUID."""
        with self.connection(write=True) as db:
            if _has_delegations(db):
                db.execute("DELETE FROM delegated_grants WHERE project=?", (project,))
            db.execute("DELETE FROM grants WHERE project=?", (project,))
            db.execute("DELETE FROM exports WHERE project=?", (project,))
            require(db.execute("DELETE FROM projects WHERE id=?", (project,)).rowcount == 1)

    def assistant_projects(self, principal, project=None) -> tuple[dict, ...]:
        names = {}
        with self.connection() as db:
            for row in _scope_grants(
                db, Clock.read(), principal, project, None, action=VIEW_ASSISTANT_PROJECT
            ):
                project_id = row["project"]
                if project_id in names:
                    continue
                try:
                    manifest, _ = _granted_export(row)
                except AuthorityDenied:
                    continue
                names[project_id] = manifest["name"]
        return tuple({"id": item, "name": name} for item, name in sorted(names.items()))

    def runtime_projects(self, principal, project) -> tuple[str, ...]:
        require(isinstance(project, str) and bool(project))
        with self.connection() as db:
            grants = _scope_grants(
                db, Clock.read(), principal, project, None, action=BIND_RUNTIME_PROJECT
            )
            return tuple(sorted({row["revision"] for row in grants}))

    def runtime_project(
        self, principal, project, revision, *, grant=None, lock_timeout=None
    ) -> RuntimeProject:
        with self.runtime_project_guard(
            principal, project, revision, grant=grant, lock_timeout=lock_timeout
        ) as bound:
            return bound

    @contextmanager
    def runtime_project_guard(self, principal, project, revision, *, grant=None, lock_timeout=None):
        require(isinstance(project, str) and bool(project) and isinstance(revision, str))
        with self.connection(lock_timeout=lock_timeout) as db:
            row = next(
                current_grants(
                    db,
                    Clock.read(),
                    principal,
                    project,
                    revision,
                    action=BIND_RUNTIME_PROJECT,
                    ref=grant,
                ),
                None,
            )
            require(row is not None)
            _, identity = _granted_export(row)
            require(
                Clock.read().within(
                    row["boot_id"],
                    row["issued"],
                    row["issued_boot_ns"],
                    row["expires"],
                    row["deadline"],
                )
            )
            yield RuntimeProject(
                principal,
                project,
                revision,
                str(Path(row["catalog"]) / revision / "workspace"),
                identity.st_dev,
                identity.st_ino,
                row["root_identity"],
                row["id"],
            )

    @contextmanager
    def _snapshot_grant(self, principal, project, revision, grant, *, durable=False, task=None):
        """Grant Web, ou grant delegado só na coleta da tarefa à qual pertence.

        Um ``dg_`` sem a tarefa correspondente é recusado: ele não vale como
        ``read_snapshot`` geral em submissão, leitura ou cancelamento Web.
        """
        require(type(grant) is str and (_GRANT.fullmatch(grant) or _DELEGATED.fullmatch(grant)))
        delegated = _DELEGATED.fullmatch(grant) is not None
        require(delegated == (task is not None))
        with self.connection() as db:
            if delegated:
                require(isinstance(project, str) and project and isinstance(revision, str))
                row = _delegated_grant(db, Clock.read(), principal, project, revision, ref=grant)
                if row is not None and row["task_id"] != task:
                    row = None
            else:
                row = next(
                    current_grants(
                        db,
                        Clock.read(),
                        principal,
                        project,
                        revision,
                        action=READ_SNAPSHOT,
                        ref=grant,
                    ),
                    None,
                )
            if row is None:
                raise AuthorityDenied()
            if durable:
                self.require_active_audit_state(db)
            yield row

    @contextmanager
    def snapshot_access(self, principal, project, revision, grant, *, task=None):
        """Vincula metadados de auditoria ao grant vigente e à exportação atestada no cadastro."""
        with self._snapshot_grant(
            principal, project, revision, grant, durable=True, task=task
        ) as row:
            yield SnapshotAccess(row["root_identity"], row["fingerprint"], row["epoch"])

    @contextmanager
    def _guard(self, principal, project, revision, grant, task=None):
        with self._snapshot_grant(principal, project, revision, grant, task=task) as row:
            yield tuple(
                row[k]
                for k in (
                    "catalog",
                    "catalog_identity",
                    "root_identity",
                    "fingerprint",
                    "issued",
                    "expires",
                    "deadline",
                    "boot_id",
                    "issued_boot_ns",
                )
            )

    def capture(self, principal, project, revision, grant, inbox, *, task=None):
        """Só para adaptadores confiáveis; nunca passar o principal do payload."""
        require(type(inbox) is queue.Queue and inbox.maxsize > 0)

        def guard():
            return self._guard(principal, project, revision, grant, task)

        try:
            with ExitStack() as stack:
                with guard() as selected:
                    path, ci, ri, expected, issued, expires, deadline, generation, issued_boot = (
                        selected
                    )
                    with ExitStack() as dispatch:
                        cat, chain = open_directory(dispatch, Path(path))
                        require(_identity(cat) == ci)
                        version = open_fd(dispatch, revision, DIRECTORY, parent=cat)
                        _attest_chain([*chain, (cat, revision, version)])
                        require(_manifest(cat, version, revision) == expected)
                with guard() as target:
                    require(target == selected)
                    cat, version, root, chain = stack.enter_context(_export(Path(path), revision))

                    def attest():
                        _attest_chain(chain)
                        require((_identity(cat), _identity(root)) == (ci, ri))
                        require(_manifest(cat, version, revision) == expected)

                    attest()
                result = capture_authorized_root(
                    version, "workspace", root, limits=LIMITS, guard=guard
                )
                validate_capture(result, limits=LIMITS, require_contents=True)
                contents = result.contents
                assert contents is not None
                files = {
                    safe_path(e.path): (contents[e.path], 0o755 if e.mode & 0o111 else 0o644)
                    for e in result.entries
                    if e.kind == "file"
                }
                require(fingerprint_files(files) == expected)
                snapshot = Snapshot(
                    project, revision, expected, result.entries, MappingProxyType(contents), ri
                )
                with guard() as current:
                    require(current == target)
                    attest()
                    require(Clock.read().within(generation, issued, issued_boot, expires, deadline))
                    inbox.put_nowait(snapshot)
        except (OSError, sqlite3.Error, FilesystemError, ValueError, queue.Full):
            raise AuthorityDenied() from None


def _granted_export(row):
    try:
        with _export(Path(row["catalog"]), row["revision"]) as (cat, ver, root, chain):
            require(
                (_identity(cat), _identity(root)) == (row["catalog_identity"], row["root_identity"])
            )
            manifest = _manifest_data(cat, ver, row["revision"])
            require(manifest["baseline_fingerprint"] == row["fingerprint"])
            _attest_chain(chain)
            return manifest, os.fstat(root)
    except (OSError, FilesystemError, ValueError):
        raise AuthorityDenied() from None
