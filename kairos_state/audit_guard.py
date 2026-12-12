"""Vincula o estado operacional de auditoria a um selo fora dos backups."""

from __future__ import annotations

import fcntl
import hmac
import json
import os
import re
import secrets
import sqlite3
import stat
import time
from contextlib import ExitStack, closing, contextmanager, suppress
from pathlib import Path

from kairos_filesystem.descriptors import (
    check_chain,
    open_directory,
    open_fd,
    rename_no_replace,
    require_sqlite_without_sidecars,
    same_entry,
)
from kairos_state.connection import connect, default_db_path, read_connection, read_schema_version
from kairos_state.schema import SCHEMA_VERSION

_LOCK = "audit-state.lock"
_SEAL = "audit-state.seal"
_RESTORE = "audit-state.restore"


class AuditRestoreUnverified(RuntimeError):
    """O banco e a custódia externa não comprovam o mesmo estado."""


def _private_identity(descriptor: int, *, directory: bool = False) -> tuple[int, int]:
    observed = os.fstat(descriptor)
    expected_mode = 0o700 if directory else 0o600
    regular = stat.S_ISDIR(observed.st_mode) if directory else stat.S_ISREG(observed.st_mode)
    if (
        not regular
        or observed.st_uid != os.geteuid()
        or stat.S_IMODE(observed.st_mode) != expected_mode
        or (not directory and observed.st_nlink != 1)
    ):
        raise AuditRestoreUnverified("unsafe_custody")
    return observed.st_dev, observed.st_ino


def _lock(fd: int, *, write: bool):
    deadline = time.monotonic() + 1.0
    mode = fcntl.LOCK_EX if write else fcntl.LOCK_SH
    while True:
        try:
            fcntl.flock(fd, mode | fcntl.LOCK_NB)
            return
        except BlockingIOError:
            if time.monotonic() >= deadline:
                raise
            time.sleep(0.01)


def _restore_fields(record):
    if (
        not isinstance(record, dict)
        or record.keys()
        != {"ticket", "prior", "hold", "token", "lock", "collector", "floor", "target", "complete"}
        or type(record["ticket"]) is not str
        or not re.fullmatch(r"[a-f0-9]{32}", record["ticket"])
        or any(
            type(record[k]) is not str or not re.fullmatch(r"[a-f0-9]{64}", record[k])
            for k in ("prior", "hold", "token")
        )
        or type(record["floor"]) is not int
        or type(record["complete"]) is not bool
    ):
        raise AuditRestoreUnverified("invalid_restore_marker")
    target = record["target"]
    if target is None and not record["complete"]:
        return
    if not isinstance(target, dict) or target.keys() != {"state", "authority", "before", "epoch"}:
        raise AuditRestoreUnverified("invalid_restore_target")
    if type(target["epoch"]) is not int:
        raise AuditRestoreUnverified("invalid_restore_target")


class AuditStateGuard:
    def __init__(self, db_path: Path, anchor: Path, authority_home: Path):
        self._path = db_path.absolute()
        self._anchor = anchor
        self._protected_roots = (self._path.parent, authority_home, default_db_path().parent)

    def _anchor_files(self, handles, *, write, provision):
        anchor = self._anchor
        if not anchor.is_absolute() or any(
            anchor.resolve().is_relative_to(root.resolve()) for root in self._protected_roots
        ):
            raise AuditRestoreUnverified("anchor_inside_backup")
        directory, chain = open_directory(handles, anchor)
        _private_identity(directory, directory=True)
        flags = os.O_RDWR | os.O_NONBLOCK
        if provision:
            flags |= os.O_CREAT
        lock = open_fd(handles, _LOCK, flags, parent=directory)
        lock_identity = _private_identity(lock)
        _lock(lock, write=write)
        check_chain(chain)
        same_entry(directory, _LOCK, lock)
        try:
            seal = open_fd(handles, _SEAL, os.O_RDONLY | os.O_NONBLOCK, parent=directory)
        except FileNotFoundError:
            if not provision:
                raise
            seal = None
        if seal is not None:
            _private_identity(seal)
            same_entry(directory, _SEAL, seal)
        return directory, chain, lock, lock_identity, seal

    def _database_file(self, handles):
        directory, chain = open_directory(handles, self._path.parent)
        descriptor = open_fd(
            handles, self._path.name, os.O_RDONLY | os.O_NONBLOCK, parent=directory
        )
        observed = os.fstat(descriptor)
        if not stat.S_ISREG(observed.st_mode) or observed.st_nlink != 1:
            raise AuditRestoreUnverified("unsafe_state_file")
        return directory, chain, descriptor, (observed.st_dev, observed.st_ino)

    @contextmanager
    def connection(self, *, write: bool = False, provision: bool = False):
        with ExitStack() as handles:
            try:
                directory, chain, lock, lock_identity, seal = self._anchor_files(
                    handles, write=write, provision=provision
                )
                restoring = self._read_restore(handles, directory, lock_identity)
                if restoring is not None and not restoring["complete"]:
                    raise AuditRestoreUnverified("restore_pending")
                db_dir, db_chain, descriptor, identity = self._database_file(handles)
            except FileNotFoundError:
                raise AuditRestoreUnverified("missing_binding") from None

            def attest():
                check_chain(chain)
                check_chain(db_chain)
                same_entry(directory, _LOCK, lock)
                same_entry(db_dir, self._path.name, descriptor)

            sqlite_path = Path(f"/proc/self/fd/{db_dir}") / self._path.name
            if write:
                db = handles.enter_context(closing(connect(sqlite_path)))
                if db.execute("PRAGMA synchronous").fetchone()[0] < 2:
                    raise sqlite3.DatabaseError("durabilidade SQLite insuficiente")
                db.create_function("kairos_audit_writer", 0, lambda: 1)
            else:
                db = handles.enter_context(read_connection(sqlite_path))
            with db:
                db.execute("BEGIN IMMEDIATE" if write else "BEGIN")
                attest()
                if read_schema_version(db) != SCHEMA_VERSION:
                    raise sqlite3.DatabaseError("versão de state.db incompatível")
                row = db.execute("SELECT token FROM audit_state_guard WHERE singleton=1").fetchone()
                current = row["token"] if row is not None else None
                candidate = self._verify_seal(
                    seal, current, identity, lock_identity, provision=provision
                )

                changes = db.total_changes
                yield db
                if write and (current is None or db.total_changes != changes):
                    attest()
                    if seal is not None:
                        same_entry(directory, _SEAL, seal)
                    resume = provision and candidate is not None
                    token = candidate if resume else secrets.token_hex(32)
                    db.execute(
                        """INSERT INTO audit_state_guard (singleton,token) VALUES (1,?)
                        ON CONFLICT(singleton) DO UPDATE SET token=excluded.token""",
                        (token,),
                    )
                    if not resume:
                        payload = {
                            "token": token,
                            "previous": current,
                            "database": identity,
                            "lock": lock_identity,
                        }
                        self._publish(directory, payload, provision=provision)

    def _verify_seal(self, seal, current, database, lock, *, provision):
        if seal is None:
            if current is not None:
                raise AuditRestoreUnverified("missing_seal_for_bound_state")
            return None
        payload = self._read_seal(seal, database, lock)
        candidate, previous = payload["token"], payload["previous"]
        if provision and previous is not None:
            raise AuditRestoreUnverified("seal_already_advanced")
        if current != candidate and not (provision and current is None):
            reason = "previous_state" if current == previous else "state_mismatch"
            raise AuditRestoreUnverified(reason)
        return candidate

    def _read_restore(self, handles, directory, lock):
        try:
            fd = open_fd(handles, _RESTORE, os.O_RDONLY | os.O_NONBLOCK, parent=directory)
        except FileNotFoundError:
            return None
        _private_identity(fd)
        same_entry(directory, _RESTORE, fd)
        raw = os.read(fd, 2049)
        if len(raw) > 2048:
            raise AuditRestoreUnverified("invalid_restore_marker")
        try:
            record = json.loads(raw)
        except ValueError:
            raise AuditRestoreUnverified("invalid_restore_marker") from None
        _restore_fields(record)
        if record["lock"] != list(lock):
            raise AuditRestoreUnverified("restore_lock_changed")
        return record

    def prepare_restore(self, *, collector, epoch):
        with ExitStack() as handles:
            directory, chain, lock, lock_identity, seal = self._anchor_files(
                handles, write=True, provision=False
            )
            prior = self._read_restore(handles, directory, lock_identity)
            payload = self._read_seal(seal, None, lock_identity)
            check_chain(chain)
            same_entry(directory, _LOCK, lock)
            same_entry(directory, _SEAL, seal)
            if prior is not None and not prior["complete"]:
                if prior["collector"] != list(collector):
                    raise AuditRestoreUnverified("restore_collector_changed")
                if prior["target"] is None and hmac.compare_digest(
                    payload["token"], prior["prior"]
                ):
                    self._publish(directory, payload | {"token": prior["hold"]}, provision=False)
                return prior["ticket"], prior["floor"]
            record = {
                "ticket": secrets.token_hex(16),
                "prior": payload["token"],
                "hold": secrets.token_hex(32),
                "token": secrets.token_hex(32),
                "lock": lock_identity,
                "collector": collector,
                "floor": epoch,
                "target": None,
                "complete": False,
            }
            self._publish(directory, record, provision=prior is None, name=_RESTORE)
            self._publish(directory, payload | {"token": record["hold"]}, provision=False)
            return record["ticket"], epoch

    @contextmanager
    def restore_connection(self, ticket, *, collector, authority, epoch):
        with ExitStack() as handles:
            directory, chain, lock, identity, seal = self._anchor_files(
                handles, write=True, provision=False
            )
            record = self._read_restore(handles, directory, identity)
            if record is None or record["ticket"] != ticket:
                raise AuditRestoreUnverified("restore_not_prepared")
            if record["complete"]:
                raise AuditRestoreUnverified("restore_already_complete")
            if record["collector"] != list(collector):
                raise AuditRestoreUnverified("restore_collector_changed")
            db_dir, db_chain, fd, observed = self._database_file(handles)
            require_sqlite_without_sidecars(db_dir, self._path.name)
            payload = self._read_seal(seal, None, identity)
            token = payload["token"]
            if not any(
                hmac.compare_digest(token, record[key]) for key in ("prior", "hold", "token")
            ):
                raise AuditRestoreUnverified("restore_seal_changed")
            if hmac.compare_digest(token, record["token"]) and payload["database"] != list(
                observed
            ):
                raise AuditRestoreUnverified("restore_target_changed")
            sqlite_path = Path(f"/proc/self/fd/{db_dir}") / self._path.name
            with closing(connect(sqlite_path)) as db, db:
                db.execute("BEGIN IMMEDIATE")
                check_chain(chain)
                check_chain(db_chain)
                same_entry(directory, _LOCK, lock)
                same_entry(directory, _SEAL, seal)
                same_entry(db_dir, self._path.name, fd)
                self._reseal(
                    db,
                    record,
                    directory,
                    collector=collector,
                    authority=authority,
                    epoch=epoch,
                    observed=observed,
                )
            yield record["target"]["epoch"]
            check_chain(chain)
            check_chain(db_chain)
            same_entry(directory, _LOCK, lock)
            same_entry(db_dir, self._path.name, fd)
            self.finish_restore(directory, record)

    def _reseal(self, db, record, directory, *, collector, authority, epoch, observed):
        if read_schema_version(db) != SCHEMA_VERSION:
            raise AuditRestoreUnverified("restore_schema_incompatible")
        if db.execute("PRAGMA synchronous").fetchone()[0] < 2:
            raise AuditRestoreUnverified("restore_unsafe_sqlite")
        row = db.execute("SELECT token FROM audit_state_guard WHERE singleton=1").fetchone()
        if row is None:
            raise AuditRestoreUnverified("restore_candidate_unsealed")
        before = row["token"]
        if (
            db.execute(
                """SELECT 1 FROM audit_runs WHERE execution_state='running'
            AND (collector_device IS NOT ? OR collector_inode IS NOT ?) LIMIT 1""",
                collector,
            ).fetchone()
            is not None
        ):
            raise AuditRestoreUnverified("restore_unverified_collector")
        target = record["target"]
        if target is None:
            target = {
                "state": list(observed),
                "authority": list(authority),
                "before": before,
                "epoch": max(epoch + 1, record["floor"] + 2),
            }
            record["target"] = target
            self._publish(directory, record, provision=False, name=_RESTORE)
        if (
            target["state"] != list(observed)
            or target["authority"] != list(authority)
            or before not in (target["before"], record["token"])
            or epoch > target["epoch"]
        ):
            raise AuditRestoreUnverified("restore_target_changed")
        db.create_function("kairos_audit_writer", 0, lambda: 1)
        db.execute(
            """UPDATE audit_runs SET execution_state='interrupted', error_code='audit_interrupted',
                ended_at=MAX(?,started_at,COALESCE(cancel_requested_at,started_at))
            WHERE execution_state='running'""",
            (time.time(),),
        )
        # A restauração interrompe as coletas; a vaga pesada delas fica livre.
        db.execute(
            """UPDATE task_heavy_slot SET source_kind=NULL,source_id=NULL,holder=NULL,
                acquired_at=NULL WHERE slot=1 AND source_kind='audit_run'"""
        )
        db.execute(
            """INSERT INTO audit_state_guard (singleton,token) VALUES (1,?)
            ON CONFLICT(singleton) DO UPDATE SET token=excluded.token""",
            (record["token"],),
        )
        self._publish(
            directory,
            {
                "token": record["token"],
                "previous": record["prior"],
                "database": observed,
                "lock": record["lock"],
            },
            provision=False,
        )

    def finish_restore(self, directory, record):
        record["complete"] = True
        self._publish(directory, record, provision=False, name=_RESTORE)

    @staticmethod
    def _read_seal(fd, database, lock):
        raw = os.read(fd, 513)
        if len(raw) > 512:
            raise AuditRestoreUnverified("invalid_seal")
        try:
            payload = json.loads(raw)
        except ValueError:
            raise AuditRestoreUnverified("invalid_seal") from None
        if (
            not isinstance(payload, dict)
            or payload.keys() != {"token", "previous", "database", "lock"}
            or type(payload["token"]) is not str
            or not re.fullmatch(r"[a-f0-9]{64}", payload["token"])
            or not isinstance(payload["database"], list)
            or len(payload["database"]) != 2
            or any(type(value) is not int for value in payload["database"])
            or (database is not None and payload["database"] != list(database))
            or payload["lock"] != list(lock)
            or (
                payload["previous"] is not None
                and (
                    type(payload["previous"]) is not str
                    or not re.fullmatch(r"[a-f0-9]{64}", payload["previous"])
                )
            )
        ):
            raise AuditRestoreUnverified("invalid_seal_binding")
        return payload

    @staticmethod
    def _publish(directory, payload, *, provision, name=_SEAL):
        temporary = ".audit-state-" + secrets.token_hex(12)
        with ExitStack() as handles:
            fd = open_fd(handles, temporary, os.O_WRONLY | os.O_CREAT | os.O_EXCL, parent=directory)
            try:
                with os.fdopen(fd, "w", encoding="ascii", closefd=False) as out:
                    json.dump(payload, out)
                    out.flush()
                    os.fsync(out.fileno())
                if provision:
                    # Também sincroniza o diretório que contém a nova trava.
                    rename_no_replace(directory, temporary, directory, name)
                else:
                    os.replace(temporary, name, src_dir_fd=directory, dst_dir_fd=directory)
                    os.fsync(directory)
            finally:
                with suppress(FileNotFoundError):
                    os.unlink(temporary, dir_fd=directory)
