"""Estado local da autoridade de auditoria. Só a administração cria o store."""

from __future__ import annotations

import fcntl
import math
import os
import sqlite3
import stat
import time
import uuid
from contextlib import ExitStack, closing, contextmanager
from dataclasses import dataclass
from pathlib import Path

from kairos_filesystem.descriptors import (
    check_chain,
    open_directory,
    open_fd,
    require_sqlite_without_sidecars,
    same_entry,
)

DB = "audit-authority.sqlite3"
LOCK = "audit-authority.lock"
COLLECTOR_LOCK = "audit-collector.lock"
SCHEMA_VERSION = 3
AUDIT_INSTALLATION = """
CREATE TABLE IF NOT EXISTS audit_state_installation (
    singleton INTEGER PRIMARY KEY CHECK(singleton = 1),
    active INTEGER NOT NULL CHECK(active IN (0,1))
)
"""
SCHEMA = """
CREATE TABLE policy (singleton INTEGER PRIMARY KEY CHECK(singleton=1), epoch INTEGER NOT NULL);
INSERT INTO policy VALUES(1,1);
CREATE TABLE binding(lock_dev INTEGER, lock_ino INTEGER, db_dev INTEGER, db_ino INTEGER);
CREATE TABLE projects(id TEXT PRIMARY KEY, catalog TEXT NOT NULL UNIQUE, catalog_identity TEXT NOT NULL UNIQUE);
CREATE TABLE exports(project TEXT NOT NULL REFERENCES projects(id), revision TEXT NOT NULL,
    root_identity TEXT NOT NULL, fingerprint TEXT NOT NULL, PRIMARY KEY(project,revision));
CREATE TABLE grants(id TEXT PRIMARY KEY, principal TEXT NOT NULL, project TEXT NOT NULL,
    revision TEXT NOT NULL, action TEXT NOT NULL, epoch INTEGER NOT NULL, expires INTEGER NOT NULL,
    issued REAL NOT NULL, deadline REAL NOT NULL, revoked INTEGER NOT NULL DEFAULT 0,
    FOREIGN KEY(project,revision) REFERENCES exports(project,revision));
"""
EXCEPTION_SCHEMA = """
DROP TABLE grants;
CREATE TABLE grants (id TEXT PRIMARY KEY, principal TEXT NOT NULL, project TEXT NOT NULL,
    revision TEXT NOT NULL, action TEXT NOT NULL, epoch INTEGER NOT NULL, expires INTEGER NOT NULL,
    issued REAL NOT NULL, deadline INTEGER NOT NULL, revoked INTEGER NOT NULL DEFAULT 0,
    boot_id TEXT NOT NULL, issued_boot_ns INTEGER NOT NULL,
    FOREIGN KEY(project,revision) REFERENCES exports(project,revision));
CREATE INDEX audit_grant_scope ON grants(principal, project, revision, action, epoch);
CREATE TABLE audit_proofs (
    id TEXT PRIMARY KEY, principal TEXT NOT NULL, read_grant TEXT NOT NULL,
    project TEXT NOT NULL, revision TEXT NOT NULL, export_identity TEXT NOT NULL,
    fingerprint TEXT NOT NULL, profile TEXT NOT NULL, profile_version INTEGER NOT NULL,
    policy_epoch INTEGER NOT NULL, created_at REAL NOT NULL, created_boot_ns INTEGER NOT NULL,
    boot_id TEXT NOT NULL, projection TEXT NOT NULL);
CREATE TABLE audit_intents (
    id TEXT PRIMARY KEY, run_id TEXT NOT NULL REFERENCES audit_proofs(id) ON DELETE CASCADE,
    action TEXT NOT NULL CHECK(action='approve_audit_exception'), principal TEXT NOT NULL,
    finding_key TEXT NOT NULL, approve_grant TEXT NOT NULL, origin TEXT NOT NULL,
    transport TEXT NOT NULL, policy_epoch INTEGER NOT NULL, policy_version INTEGER NOT NULL,
    reason_code TEXT NOT NULL, expires_at INTEGER NOT NULL, issued_at REAL NOT NULL,
    issued_boot_ns INTEGER NOT NULL, deadline_boot_ns INTEGER NOT NULL, boot_id TEXT NOT NULL,
    consumed_at REAL);
CREATE TABLE audit_exceptions (
    id TEXT PRIMARY KEY, intent_id TEXT NOT NULL UNIQUE REFERENCES audit_intents(id) ON DELETE CASCADE,
    proof_run_id TEXT NOT NULL REFERENCES audit_proofs(id) ON DELETE CASCADE,
    action TEXT NOT NULL CHECK(action='approve_audit_exception'), principal TEXT NOT NULL,
    finding_key TEXT NOT NULL, approve_grant TEXT NOT NULL, read_grant TEXT NOT NULL,
    policy_epoch INTEGER NOT NULL, policy_version INTEGER NOT NULL, reason_code TEXT NOT NULL,
    issued_at REAL NOT NULL, issued_boot_ns INTEGER NOT NULL, boot_id TEXT NOT NULL,
    expires_at INTEGER NOT NULL, expires_boot_ns INTEGER NOT NULL, revoked_at REAL,
    revoked_by TEXT, revoke_grant TEXT, revocation_reason TEXT);
CREATE INDEX audit_exception_match ON audit_exceptions(principal, finding_key, policy_epoch);
CREATE TABLE audit_assessments (
    id TEXT PRIMARY KEY, run_id TEXT NOT NULL UNIQUE REFERENCES audit_proofs(id) ON DELETE CASCADE,
    policy_outcome TEXT NOT NULL, coverage_complete INTEGER NOT NULL, threshold TEXT NOT NULL,
    applied_ids TEXT NOT NULL, evaluated_at REAL NOT NULL, evaluated_boot_ns INTEGER NOT NULL,
    commit_confirmed INTEGER NOT NULL CHECK(commit_confirmed=1));
PRAGMA user_version=2;
"""
#: v3: grants delegados por tarefa (E4.2). Uma autoridade v2 continua servindo
#: as demais ações e recusa a delegação até a migração offline.
DELEGATION_SCHEMA = """
CREATE TABLE delegated_grants (
    id TEXT PRIMARY KEY, task_id TEXT NOT NULL, adapter TEXT NOT NULL, action TEXT NOT NULL,
    principal TEXT NOT NULL, project TEXT NOT NULL, revision TEXT NOT NULL,
    scope_digest TEXT NOT NULL, effective_digest TEXT NOT NULL, ancestor TEXT NOT NULL,
    epoch INTEGER NOT NULL, issued REAL NOT NULL, issued_boot_ns INTEGER NOT NULL,
    boot_id TEXT NOT NULL, expires REAL NOT NULL, deadline INTEGER NOT NULL,
    revoked INTEGER NOT NULL DEFAULT 0, closed INTEGER NOT NULL DEFAULT 0,
    UNIQUE(task_id, adapter, action));
PRAGMA user_version=3;
"""
#: Versões que servem as operações comuns; a delegação exige ``SCHEMA_VERSION``.
_SERVING_VERSIONS = (2, SCHEMA_VERSION)


class AuthorityDenied(PermissionError):
    def __init__(self):
        super().__init__("Auditoria não autorizada.")


class AuthorityMigrationRefused(RuntimeError):
    """A migração offline encontrou um estado que não sabe adotar com segurança."""


class AuthorityNotMigrated(AuthorityDenied):
    """A autoridade ainda não está na versão que guarda grants delegados."""


def delegations_enabled(db) -> bool:
    """A delegação exige a versão atual; uma v2 com a tabela avulsa não delega."""
    return db.execute("PRAGMA user_version").fetchone()[0] == SCHEMA_VERSION


class AuditStateUnbound(RuntimeError):
    """A autoridade ainda não ativou o estado operacional de auditoria."""


def require(condition):
    if not condition:
        raise AuthorityDenied()


def _private(fd, *, directory=False):
    s = os.fstat(fd)
    require(s.st_uid == os.geteuid() and not s.st_mode & 0o077)
    require(
        stat.S_ISDIR(s.st_mode)
        if directory
        else stat.S_ISREG(s.st_mode) and s.st_nlink == 1 and stat.S_IMODE(s.st_mode) == 0o600
    )


def boot_seconds():
    return time.clock_gettime(time.CLOCK_BOOTTIME)


def boot_id():
    return str(
        uuid.UUID(Path("/proc/sys/kernel/random/boot_id").read_text(encoding="ascii").strip())
    )


_NS = 10**9
_MAX_CLOCK_SKEW_SECONDS = 5


@dataclass(frozen=True, slots=True)
class Clock:
    utc: float
    boot_ns: int
    generation: str

    @classmethod
    def read(cls):
        utc, boot = time.time(), boot_seconds()
        require(math.isfinite(utc) and utc > 0 and math.isfinite(boot) and boot >= 0)
        return cls(utc, int(boot * _NS), boot_id())

    def deadline(self, expires_at):
        return self.boot_ns + int((expires_at - self.utc) * _NS)

    def within(self, generation, issued_at, issued_boot_ns, expires_at, deadline_boot_ns):
        elapsed = self.utc - issued_at
        elapsed_boot = (self.boot_ns - issued_boot_ns) / _NS
        return (
            generation == self.generation
            and elapsed >= 0
            and elapsed_boot >= 0
            and abs(elapsed - elapsed_boot) <= _MAX_CLOCK_SKEW_SECONDS
            and self.utc < expires_at
            and self.boot_ns < deadline_boot_ns
        )


def _schema(conn, ddl):
    for statement in ddl.strip().rstrip(";").split(";"):
        conn.execute(statement)


def _table_shape(conn, table="delegated_grants"):
    """Colunas e índices únicos de uma tabela; ``None`` se ela não existe."""
    exists = conn.execute(
        "SELECT 1 FROM sqlite_schema WHERE type='table' AND name=?", (table,)
    ).fetchone()
    if exists is None:
        return None
    columns = tuple(tuple(row)[1:] for row in conn.execute(f"PRAGMA table_info({table})"))
    unique = sorted(
        tuple(info[2] for info in conn.execute(f"PRAGMA index_info({index[1]})"))
        for index in conn.execute(f"PRAGMA index_list({table})")
        if index[2]
    )
    return columns, tuple(unique)


def _expected_delegation_shape():
    with closing(sqlite3.connect(":memory:")) as scratch:
        scratch.execute(DELEGATION_SCHEMA.split(";", maxsplit=1)[0])
        return _table_shape(scratch)


def _flock_within(fd, timeout: float) -> None:
    """Trava exclusiva com prazo: `BlockingIOError` se não vier até `timeout` segundos."""
    deadline = time.monotonic() + timeout
    while True:
        try:
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
            return
        except BlockingIOError:
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                raise
            time.sleep(min(0.02, remaining))


@dataclass(frozen=True, slots=True)
class CollectorLease:
    descriptor: int
    identity: tuple[int, int]


class AuthorityStore:
    def __init__(self, home: Path):
        require(home.is_absolute())
        self.home = home

    @contextmanager
    def collector_lock(self, *, recover=False, provision=False, descriptor=False):
        """Vincula coleta e prova de inatividade ao mesmo inode privado."""
        with ExitStack() as stack:
            directory, chain = open_directory(stack, self.home)
            _private(directory, directory=True)
            flags = os.O_RDWR | os.O_NONBLOCK
            try:
                if not recover or provision:
                    flags |= os.O_CREAT
                fd = open_fd(stack, COLLECTOR_LOCK, flags, parent=directory)
            except FileNotFoundError:
                if not recover:
                    raise
                yield None
                return
            _private(fd)
            try:
                lock = fcntl.LOCK_EX if recover else fcntl.LOCK_SH
                fcntl.flock(fd, lock | fcntl.LOCK_NB)
            except BlockingIOError:
                if not recover:
                    raise
                yield None
                return
            check_chain(chain)
            same_entry(directory, COLLECTOR_LOCK, fd)
            if not recover or provision:
                os.fsync(directory)
            handle = os.fstat(fd)
            identity = (handle.st_dev, handle.st_ino)
            yield CollectorLease(fd, identity) if descriptor else identity

    def collector_provisioned(self) -> bool:
        """Informa se esta autoridade já criou o inode privado do coletor."""
        with ExitStack() as stack:
            directory, chain = open_directory(stack, self.home)
            _private(directory, directory=True)
            check_chain(chain)
            try:
                os.stat(COLLECTOR_LOCK, dir_fd=directory, follow_symlinks=False)
            except FileNotFoundError:
                return False
            return True

    def attest_collector(self, fd):
        with ExitStack() as stack:
            directory, chain = open_directory(stack, self.home)
            _private(directory, directory=True)
            _private(fd)
            check_chain(chain)
            same_entry(directory, COLLECTOR_LOCK, fd)
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)

    @contextmanager
    def connection(self, *, initialize=False, write=False, lock_timeout=None):
        with self._connection(initialize=initialize, write=write, lock_timeout=lock_timeout) as (
            conn,
            _,
        ):
            yield conn

    @contextmanager
    def _connection(
        self,
        *,
        initialize=False,
        write=False,
        migrate=False,
        restore=False,
        nowait=False,
        offline=False,
        lock_timeout=None,
    ):
        with ExitStack() as stack:
            directory, _ = open_directory(stack, self.home)
            _private(directory, directory=True)
            flags = os.O_NONBLOCK | os.O_RDWR
            if initialize:
                flags |= os.O_CREAT | os.O_EXCL
            lock = open_fd(stack, LOCK, flags, parent=directory)
            _private(lock)
            if lock_timeout is not None:
                _flock_within(lock, lock_timeout)
            else:
                lock_mode = fcntl.LOCK_EX | fcntl.LOCK_NB if nowait else fcntl.LOCK_EX
                fcntl.flock(lock, lock_mode)
            same_entry(directory, LOCK, lock)
            if offline:
                require_sqlite_without_sidecars(directory, DB)
            fd = open_fd(stack, DB, flags, parent=directory)
            _private(fd)
            mode = "rw" if write or initialize else "ro"
            uri = f"file:/proc/self/fd/{directory}/{DB}?mode={mode}"
            conn = stack.enter_context(closing(sqlite3.connect(uri, uri=True, timeout=0)))
            conn.row_factory = sqlite3.Row
            same_entry(directory, DB, fd)
            conn.execute("PRAGMA foreign_keys=ON")
            lock_stat, db_stat = os.fstat(lock), os.fstat(fd)
            binding = (lock_stat.st_dev, lock_stat.st_ino, db_stat.st_dev, db_stat.st_ino)
            with conn:
                if write or initialize:
                    conn.execute("PRAGMA synchronous=FULL")
                    conn.execute("BEGIN IMMEDIATE")
                if initialize:
                    _schema(conn, SCHEMA)
                    _schema(conn, EXCEPTION_SCHEMA)
                    _schema(conn, DELEGATION_SCHEMA)
                    conn.execute("INSERT INTO binding VALUES(?,?,?,?)", binding)
                version = conn.execute("PRAGMA user_version").fetchone()[0]
                require(version in ((1, 2, SCHEMA_VERSION) if migrate else _SERVING_VERSIONS))
                if not restore:
                    require(
                        [tuple(r) for r in conn.execute("SELECT * FROM binding LIMIT 2")]
                        == [binding]
                    )
                yield conn, binding

    @contextmanager
    def install_audit_state(self):
        """Ativa o selo inicial sob as travas administrativas e de coleta."""
        with self._connection(write=True, nowait=True) as (db, _):
            status = self.audit_state_status(db)
            # O reset de restauração grava o marcador inativo mesmo numa autoridade
            # que nunca provisionou. Sem o inode do coletor, que só o
            # provisionamento cria, não há auditoria a reabrir: o provisionamento
            # inicial continua sendo a saída, e o selo de state.db segue validado.
            if status is True or (status is False and self.collector_provisioned()):
                raise AuditStateUnbound("already_installed")
            with self.collector_lock(recover=True, provision=True) as quiescent:
                if quiescent is None:
                    raise BlockingIOError()
                yield
                db.execute(AUDIT_INSTALLATION)
                db.execute(
                    """INSERT INTO audit_state_installation (singleton,active) VALUES (1,1)
                    ON CONFLICT(singleton) DO UPDATE SET active=1 WHERE active=0"""
                )

    @staticmethod
    def audit_state_status(db):
        exists = db.execute(
            "SELECT 1 FROM sqlite_schema WHERE type='table' AND name='audit_state_installation'"
        ).fetchone()
        if exists is None:
            return None
        row = db.execute("SELECT active FROM audit_state_installation WHERE singleton=1").fetchone()
        return bool(row["active"]) if row is not None else None

    def require_active_audit_state(self, db):
        if self.audit_state_status(db) is not True:
            raise AuditStateUnbound("authority_inactive")

    @contextmanager
    def active_audit_state(self):
        with self.connection() as db:
            self.require_active_audit_state(db)
            yield

    def initialize(self):
        with self.connection(initialize=True):
            pass

    def migrate(self):
        """Operação local offline até a versão atual, um degrau por vez.

        v1 → v2: grants antigos não têm geração de boot e são descartados.
        v2 → v3: tabela dos grants delegados por tarefa.
        """
        with self._connection(write=True, migrate=True) as (conn, _):
            version = conn.execute("PRAGMA user_version").fetchone()[0]
            if version == SCHEMA_VERSION:
                return
            if version == 1:
                _schema(conn, EXCEPTION_SCHEMA)
            if _table_shape(conn) is None:
                _schema(conn, DELEGATION_SCHEMA)
                return
            # Tabela avulsa criada sob demanda antes do esquema versionado.
            if _table_shape(conn) != _expected_delegation_shape():
                raise AuthorityMigrationRefused(
                    "delegated_grants existente com formato divergente; "
                    "preserve a base e trate a tabela offline antes de migrar"
                )
            conn.execute(f"PRAGMA user_version={SCHEMA_VERSION}")

    def reset_after_restore(self):
        """Operação local offline antes de servir um backup instalado em novo inode."""
        with self._connection(write=True, restore=True) as (conn, binding):
            old = [tuple(r) for r in conn.execute("SELECT * FROM binding LIMIT 2")]
            require(len(old) == 1 and old[0][2:] != binding[2:])
            self.reset_restore_state(conn, binding, active=False)

    @contextmanager
    def coordinate_restore(self, *, preparing):
        """Usa o lock e o coletor originais até concluir a fase administrativa."""
        with self._connection(write=True, restore=not preparing, nowait=True, offline=True) as (
            db,
            binding,
        ):
            old = [tuple(row) for row in db.execute("SELECT * FROM binding LIMIT 2")]
            require(len(old) == 1 and old[0][:2] == binding[:2])
            with self.collector_lock(recover=True) as collector:
                if collector is None:
                    raise BlockingIOError()
                yield db, binding, collector

    @staticmethod
    def reset_restore_state(conn, binding, *, active, epoch=None):
        if epoch is None:
            require(conn.execute("UPDATE policy SET epoch=epoch+1 WHERE singleton=1").rowcount == 1)
        else:
            require(
                conn.execute(
                    "UPDATE policy SET epoch=? WHERE singleton=1 AND epoch<=?", (epoch, epoch)
                ).rowcount
                == 1
            )
        conn.execute(
            """UPDATE audit_exceptions SET revoked_at=?,revoked_by='local:restore',
            revocation_reason='authority_restored' WHERE revoked_at IS NULL""",
            (Clock.read().utc,),
        )
        conn.execute("DELETE FROM grants")
        if conn.execute(
            "SELECT 1 FROM sqlite_schema WHERE type='table' AND name='delegated_grants'"
        ).fetchone():
            conn.execute("DELETE FROM delegated_grants")
        conn.execute("DELETE FROM exports")
        conn.execute("DELETE FROM projects")
        conn.execute(AUDIT_INSTALLATION)
        conn.execute(
            """INSERT INTO audit_state_installation (singleton,active) VALUES (1,?)
            ON CONFLICT(singleton) DO UPDATE SET active=excluded.active""",
            (int(active),),
        )
        conn.execute("DELETE FROM binding")
        conn.execute("INSERT INTO binding VALUES(?,?,?,?)", binding)
