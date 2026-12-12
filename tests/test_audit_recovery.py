import os
import sqlite3
from contextlib import closing
from time import time
from uuid import uuid4

import pytest
from test_audit_service import PRINCIPAL
from test_security_snapshot import register

from kairos_filesystem.contract import FilesystemError
from kairos_security.recovery import AuditRecovery
from kairos_security.service import AuditRunFailed, AuditService
from kairos_state import connect, initialize_schema
from kairos_state.audit_guard import AuditRestoreUnverified
from kairos_tools.audit_store import DB, AuthorityDenied


@pytest.fixture
def installation(tmp_path):
    authority, selectors, _ = register(tmp_path, {"example.py": b"value = 42\n"})
    state = tmp_path / "data" / "state.db"
    anchor = tmp_path / "outside-backups"
    anchor.mkdir(mode=0o700)
    with closing(connect(state)) as db:
        initialize_schema(db)
    service = AuditService(authority, state, anchor=anchor)
    service.provision()
    return authority, selectors, state, service, AuditRecovery(authority, state, anchor=anchor)


def test_reabre_duas_bases_sem_revalidar_grants_antigos(installation, tmp_path):
    authority, selectors, state, service, recovery = installation
    before_key = str(uuid4())
    run_id = service.submit(principal=PRINCIPAL, idempotency_key=before_key, **selectors)
    state_backup = tmp_path / "state-copy"
    auth_backup = tmp_path / "authority-copy"
    with closing(connect(state)) as live, closing(sqlite3.connect(state_backup)) as copy:
        live.backup(copy)
    with authority.connection() as live, closing(sqlite3.connect(auth_backup)) as copy:
        live.backup(copy)
    auth_backup.chmod(0o600)
    after_key = str(uuid4())
    absent_from_backup = service.submit(principal=PRINCIPAL, idempotency_key=after_key, **selectors)

    authority.invalidate_policy()
    with authority.connection() as db:
        floor = db.execute("SELECT epoch FROM policy").fetchone()[0]
    ticket = recovery.prepare()
    with authority.connection() as db:
        assert db.execute("SELECT epoch FROM policy").fetchone()[0] == floor + 1
        assert db.execute("SELECT count(*) FROM grants").fetchone()[0] == 0
    assert recovery.prepare() == ticket
    os.replace(state_backup, state)
    os.replace(auth_backup, authority.home / DB)
    with pytest.raises((AuditRunFailed, AuthorityDenied)):
        service.submit(principal=PRINCIPAL, idempotency_key=after_key, **selectors)
    with pytest.raises(AuditRestoreUnverified):
        recovery.reopen(uuid4().hex)
    recovery.reopen(ticket)
    with authority.connection() as db:
        assert db.execute("SELECT epoch FROM policy").fetchone()[0] >= floor + 2
        assert db.execute("SELECT count(*) FROM grants").fetchone()[0] == 0
    with pytest.raises(AuditRestoreUnverified, match="restore_already_complete"):
        recovery.reopen(ticket)
    with pytest.raises(AuthorityDenied):
        service.submit(principal=PRINCIPAL, idempotency_key=after_key, **selectors)

    revision = selectors["revision"]
    project = authority.register(tmp_path / "catalog", revision)
    grant = authority.grant(PRINCIPAL, project, revision, expires=int(time()) + 120)
    new_run = service.submit(
        principal=PRINCIPAL,
        project=project,
        revision=revision,
        grant=grant,
        idempotency_key=str(uuid4()),
    )
    with pytest.raises(AuthorityDenied):
        service.get(run_id, principal=PRINCIPAL, grant=grant)
    with closing(connect(state)) as db:
        ids = {row[0] for row in db.execute("SELECT id FROM audit_runs")}
    assert {run_id, new_run} <= ids
    assert absent_from_backup not in ids


def test_queda_antes_de_reabrir_preserva_bloqueio_e_permite_repetir(installation, monkeypatch):
    authority, selectors, _, service, recovery = installation
    ticket = recovery.prepare()
    complete = recovery._state.finish_restore

    def crash(*args, **kwargs):
        with authority.collector_lock(recover=True) as still_active:
            assert still_active is None
        raise OSError("falha sintética antes de confirmar a marca")

    monkeypatch.setattr(recovery._state, "finish_restore", crash)
    with pytest.raises(OSError):
        recovery.reopen(ticket)
    revision = selectors["revision"]
    catalog = authority.home.parent / "catalog"
    project = authority.register(catalog, revision)
    grant = authority.grant(PRINCIPAL, project, revision, expires=int(time()) + 120)
    with pytest.raises(AuditRunFailed, match="audit_restore_unverified"):
        service.submit(
            principal=PRINCIPAL,
            project=project,
            revision=revision,
            grant=grant,
            idempotency_key=str(uuid4()),
        )

    monkeypatch.setattr(recovery._state, "finish_restore", complete)
    recovery.reopen(ticket)
    project = authority.register(catalog, revision)
    grant = authority.grant(PRINCIPAL, project, revision, expires=int(time()) + 120)
    assert service.submit(
        principal=PRINCIPAL,
        project=project,
        revision=revision,
        grant=grant,
        idempotency_key=str(uuid4()),
    )


def test_preparo_recusa_enquanto_coletor_esta_ativo(installation):
    authority, _, _, _, recovery = installation
    with authority.collector_lock(), pytest.raises(AuditRestoreUnverified, match="restore_busy"):
        recovery.prepare()


def test_reabertura_recusa_sidecar_de_outro_banco(installation):
    _, _, state, _, recovery = installation
    ticket = recovery.prepare()
    wal = state.with_name(state.name + "-wal")
    wal.write_bytes(b"journal sintetico de outro inode")
    with pytest.raises(FilesystemError, match="sidecars"):
        recovery.reopen(ticket)
    assert wal.read_bytes() == b"journal sintetico de outro inode"
    wal.unlink()
    recovery.reopen(ticket)


def test_repeticao_recusa_outro_inode_depois_de_vincular_a_copia(
    installation, monkeypatch, tmp_path
):
    _, _, state, _, recovery = installation
    candidate = tmp_path / "candidate"
    with closing(connect(state)) as live, closing(sqlite3.connect(candidate)) as copy:
        live.backup(copy)
    ticket = recovery.prepare()

    def crash(*_args, **_kwargs):
        raise OSError("interrupção sintética antes de concluir")

    monkeypatch.setattr(recovery._state, "finish_restore", crash)
    with pytest.raises(OSError):
        recovery.reopen(ticket)
    os.replace(candidate, state)
    with pytest.raises(AuditRestoreUnverified, match="restore_target_changed"):
        recovery.reopen(ticket)


def test_reabertura_encerra_coleta_que_perdeu_o_supervisor(installation, monkeypatch):
    _, selectors, state, service, recovery = installation
    key = str(uuid4())

    def stopped(*_args, **_kwargs):
        raise KeyboardInterrupt

    monkeypatch.setattr(service, "_collect", stopped)
    with pytest.raises(KeyboardInterrupt):
        service.submit(principal=PRINCIPAL, idempotency_key=key, **selectors)

    recovery.reopen(recovery.prepare())
    with closing(connect(state)) as db:
        run = db.execute(
            """SELECT execution_state,policy_outcome,ended_at,result_json
            FROM audit_runs WHERE idempotency_key=?""",
            (key,),
        ).fetchone()
    assert run["execution_state"] == "interrupted"
    assert run["policy_outcome"] == "unknown"
    assert run["ended_at"] is not None and run["result_json"] is None


def test_falha_entre_publicar_selo_e_commit_permite_repetir(installation):
    _, _, state, _, recovery = installation
    ticket = recovery.prepare()
    with closing(connect(state)) as db, db:
        db.execute("CREATE TABLE parent (id INTEGER PRIMARY KEY)")
        db.execute(
            """CREATE TABLE child (
                id INTEGER REFERENCES parent(id) DEFERRABLE INITIALLY DEFERRED)"""
        )
        db.execute(
            """CREATE TRIGGER late_failure AFTER UPDATE ON audit_state_guard
            BEGIN INSERT INTO child VALUES (1); END"""
        )
    with pytest.raises(sqlite3.IntegrityError):
        recovery.reopen(ticket)
    with closing(connect(state)) as db, db:
        assert db.execute("SELECT count(*) FROM child").fetchone()[0] == 0
        db.execute("DROP TRIGGER late_failure")
    recovery.reopen(ticket)


def test_coletor_desconhecido_na_copia_permite_corrigir_antes_de_vincular(installation, tmp_path):
    authority, selectors, state, service, recovery = installation
    service.submit(principal=PRINCIPAL, idempotency_key=str(uuid4()), **selectors)
    safe = tmp_path / "safe-copy"
    with closing(connect(state)) as db, closing(sqlite3.connect(safe)) as backup:
        db.backup(backup)
    ticket = recovery.prepare()
    with closing(connect(state)) as db, db:
        db.create_function("kairos_audit_writer", 0, lambda: 1)
        db.execute(
            """UPDATE audit_runs SET execution_state='running', policy_outcome='unknown',
                result_json=NULL, error_code=NULL, ended_at=NULL, collector_device=NULL,
                collector_inode=NULL"""
        )
    with pytest.raises(AuditRestoreUnverified, match="restore_unverified_collector"):
        recovery.reopen(ticket)
    os.replace(safe, state)
    recovery.reopen(ticket)
    with authority.connection() as db:
        assert authority.audit_state_status(db) is True
