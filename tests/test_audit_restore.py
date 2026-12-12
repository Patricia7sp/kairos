import fcntl
import os
import sqlite3
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from pathlib import Path
from threading import Event
from time import time
from uuid import uuid4

import pytest
from test_audit_service import PRINCIPAL, inline_audit_service
from test_security_snapshot import register

from kairos_security import snapshot as scanner
from kairos_security.service import AuditRunFailed
from kairos_state import connect, initialize_schema
from kairos_tools.audit_store import DB


@pytest.fixture
def environment(tmp_path):
    authority, selectors, _ = register(tmp_path, {"example.py": b"value = 42\n"})
    state = tmp_path / "data" / "state.db"
    with closing(connect(state)) as conn:
        initialize_schema(conn)
    anchor = tmp_path / "admin"
    anchor.mkdir(mode=0o700)
    return authority, selectors, state, anchor


def test_restaura_copia_antiga_no_mesmo_inode_e_recusa_reexecucao(environment, monkeypatch):
    authority, selectors, state, anchor = environment
    service = inline_audit_service(authority, state, anchor=anchor)
    service.provision()
    key = str(uuid4())
    with closing(sqlite3.connect(":memory:")) as backup, closing(connect(state)) as live:
        live.backup(backup)
        service.submit(principal=PRINCIPAL, idempotency_key=key, **selectors)
        inode = state.stat().st_ino
        backup.backup(live)
    assert state.stat().st_ino == inode

    def deny_capture(*_args, **_kwargs):
        pytest.fail("o estado restaurado não pode reexecutar uma coleta")

    monkeypatch.setattr(authority, "capture", deny_capture)
    reopened = inline_audit_service(authority, state, anchor=anchor)
    with pytest.raises(AuditRunFailed, match="audit_restore_unverified"):
        reopened.submit(principal=PRINCIPAL, idempotency_key=key, **selectors)


def test_commit_recusado_depois_de_selar_bloqueia_a_admissao(environment, monkeypatch):
    authority, selectors, state, anchor = environment
    service = inline_audit_service(authority, state, anchor=anchor)
    service.provision()
    with closing(connect(state)) as db, db:
        db.execute("CREATE TABLE test_parent (id INTEGER PRIMARY KEY)")
        db.execute(
            """CREATE TABLE test_child (id INTEGER REFERENCES test_parent(id)
            DEFERRABLE INITIALLY DEFERRED)"""
        )
        db.execute(
            """CREATE TRIGGER test_commit AFTER INSERT ON audit_runs
            BEGIN INSERT INTO test_child VALUES (1); END"""
        )

    def deny_capture(*_args, **_kwargs):
        pytest.fail("o coletor começou sem commit válido")

    monkeypatch.setattr(authority, "capture", deny_capture)
    key = str(uuid4())
    with pytest.raises(AuditRunFailed, match="audit_storage_failed"):
        service.submit(principal=PRINCIPAL, idempotency_key=key, **selectors)
    with closing(connect(state)) as db, db:
        assert db.execute("SELECT COUNT(*) FROM audit_runs").fetchone()[0] == 0
        db.execute("DROP TRIGGER test_commit")
    with pytest.raises(AuditRunFailed, match="audit_restore_unverified"):
        service.submit(principal=PRINCIPAL, idempotency_key=key, **selectors)


def test_execucao_exige_custodia_externa_provisionada(environment):
    authority, selectors, state, anchor = environment
    service = inline_audit_service(authority, state, anchor=anchor)
    with pytest.raises(AuditRunFailed, match="audit_restore_unverified"):
        service.submit(principal=PRINCIPAL, idempotency_key=str(uuid4()), **selectors)
    assert list(anchor.iterdir()) == []

    inside = state.parent / Path("incluso-no-backup")
    inside.mkdir(mode=0o700)
    with pytest.raises(AuditRunFailed, match="audit_restore_unverified"):
        inline_audit_service(authority, state, anchor=inside).provision()
    assert list(inside.iterdir()) == []

    service.provision()
    with pytest.raises(AuditRunFailed, match="audit_restore_unverified"):
        service.provision()
    assert service.submit(principal=PRINCIPAL, idempotency_key=str(uuid4()), **selectors)


def test_inicializacao_retomada_apos_commit_recusado(environment):
    authority, selectors, state, anchor = environment
    service = inline_audit_service(authority, state, anchor=anchor)
    with closing(connect(state)) as db, db:
        db.execute("CREATE TABLE test_parent (id INTEGER PRIMARY KEY)")
        db.execute(
            """CREATE TABLE test_child (id INTEGER REFERENCES test_parent(id)
            DEFERRABLE INITIALLY DEFERRED)"""
        )
        db.execute(
            """CREATE TRIGGER test_setup AFTER INSERT ON audit_state_guard
            BEGIN INSERT INTO test_child VALUES (1); END"""
        )
    with pytest.raises(AuditRunFailed, match="audit_storage_failed"):
        service.provision()
    with pytest.raises(AuditRunFailed, match="audit_restore_unverified"):
        service.submit(principal=PRINCIPAL, idempotency_key=str(uuid4()), **selectors)
    with closing(connect(state)) as db, db:
        db.execute("DROP TRIGGER test_setup")
    service.provision()
    assert service.submit(principal=PRINCIPAL, idempotency_key=str(uuid4()), **selectors)


def test_autoridade_ja_ativada_recusa_reprovisionamento_pos_perda(environment):
    authority, selectors, state, anchor = environment
    service = inline_audit_service(authority, state, anchor=anchor)
    service.provision()
    for path in anchor.iterdir():
        path.unlink()
    with pytest.raises(AuditRunFailed, match="audit_restore_unverified"):
        service.submit(principal=PRINCIPAL, idempotency_key=str(uuid4()), **selectors)
    with pytest.raises(AuditRunFailed, match="audit_restore_unverified"):
        service.provision()


def test_recusa_publicar_resultado_se_banco_for_restaurado_durante_coleta(environment, monkeypatch):
    authority, selectors, state, anchor = environment
    service = inline_audit_service(authority, state, anchor=anchor)
    service.provision()
    entered = Event()
    release = Event()
    audit = scanner.audit_snapshot

    def pause(snapshot):
        entered.set()
        assert release.wait(10)
        return audit(snapshot)

    monkeypatch.setattr(scanner, "audit_snapshot", pause)
    with closing(sqlite3.connect(":memory:")) as backup, closing(connect(state)) as live:
        live.backup(backup)
        with ThreadPoolExecutor(max_workers=1) as pool:
            future = pool.submit(
                service.submit, principal=PRINCIPAL, idempotency_key=str(uuid4()), **selectors
            )
            try:
                assert entered.wait(10)
                backup.backup(live)
            finally:
                release.set()
            with pytest.raises(AuditRunFailed, match="audit_restore_unverified"):
                future.result(timeout=10)
        assert live.execute("SELECT COUNT(*) FROM audit_runs").fetchone()[0] == 0


def test_reset_da_autoridade_fecha_admissoes_mesmo_com_selo_valido(environment, tmp_path):
    authority, selectors, state, anchor = environment
    service = inline_audit_service(authority, state, anchor=anchor)
    service.provision()
    saved = authority.home / "restored.sqlite3"
    with authority.connection() as source, closing(sqlite3.connect(saved)) as backup:
        source.backup(backup)
    saved.chmod(0o600)
    os.replace(saved, authority.home / DB)
    authority.reset_after_restore()

    revision = selectors["revision"]
    project = authority.register(tmp_path / "catalog", revision)
    grant = authority.grant(PRINCIPAL, project, revision, expires=int(time()) + 60)
    with pytest.raises(AuditRunFailed, match="audit_restore_unverified"):
        service.submit(
            principal=PRINCIPAL,
            project=project,
            revision=revision,
            grant=grant,
            idempotency_key=str(uuid4()),
        )
    with pytest.raises(AuditRunFailed, match="audit_restore_unverified"):
        service.provision()


def test_escrita_sqlite_fora_do_repositorio_e_recusada(environment):
    authority, selectors, state, anchor = environment
    service = inline_audit_service(authority, state, anchor=anchor)
    service.provision()
    run_id = service.submit(principal=PRINCIPAL, idempotency_key=str(uuid4()), **selectors)
    with closing(connect(state)) as db, pytest.raises(sqlite3.OperationalError):
        db.execute("DELETE FROM audit_runs WHERE id=?", (run_id,))
    assert service.get(run_id, principal=PRINCIPAL, grant=selectors["grant"]).id == run_id


def test_autoridade_inativa_fecha_consulta_cancelamento_e_checkpoint(environment, monkeypatch):
    authority, selectors, state, anchor = environment
    service = inline_audit_service(authority, state, anchor=anchor)
    service.provision()
    entered = Event()
    release = Event()
    capture = authority.capture
    key = str(uuid4())

    def pause(*args, **kwargs):
        capture(*args, **kwargs)
        entered.set()
        assert release.wait(10)

    monkeypatch.setattr(authority, "capture", pause)
    with ThreadPoolExecutor(max_workers=1) as pool:
        future = pool.submit(service.submit, principal=PRINCIPAL, idempotency_key=key, **selectors)
        try:
            assert entered.wait(10)
            run_id = service.submit(principal=PRINCIPAL, idempotency_key=key, **selectors)
            service.cancel(run_id, principal=PRINCIPAL, grant=selectors["grant"])
            with authority.connection(write=True) as db:
                db.execute("UPDATE audit_state_installation SET active=0")
        finally:
            release.set()
        with pytest.raises(AuditRunFailed, match="audit_restore_unverified"):
            future.result(timeout=10)
    for operation in (service.get, service.cancel):
        with pytest.raises(AuditRunFailed, match="audit_restore_unverified"):
            operation(run_id, principal=PRINCIPAL, grant=selectors["grant"])
    with closing(connect(state)) as db:
        row = db.execute(
            "SELECT execution_state,ended_at,result_json FROM audit_runs WHERE id=?", (run_id,)
        ).fetchone()
    assert tuple(row) == ("running", None, None)


def test_reposicao_da_autoridade_no_mesmo_inode_nao_reabre_ativacao(environment):
    authority, selectors, state, anchor = environment
    service = inline_audit_service(authority, state, anchor=anchor)
    with closing(sqlite3.connect(":memory:")) as backup:
        with authority.connection() as original:
            original.backup(backup)
        service.provision()
        service.submit(principal=PRINCIPAL, idempotency_key=str(uuid4()), **selectors)
        with closing(sqlite3.connect(authority.home / DB)) as live:
            backup.backup(live)
    with pytest.raises(AuditRunFailed, match="audit_restore_unverified"):
        service.provision()


def test_trava_ocupada_no_encerramento_preserva_resultado_incerto(environment, monkeypatch):
    authority, selectors, state, anchor = environment
    service = inline_audit_service(authority, state, anchor=anchor)
    service.provision()
    entered = Event()
    release = Event()
    audit = scanner.audit_snapshot
    key = str(uuid4())

    def pause(snapshot):
        entered.set()
        assert release.wait(10)
        return audit(snapshot)

    monkeypatch.setattr(scanner, "audit_snapshot", pause)
    with ThreadPoolExecutor(max_workers=1) as pool:
        future = pool.submit(service.submit, principal=PRINCIPAL, idempotency_key=key, **selectors)
        try:
            assert entered.wait(10)
            run_id = service.submit(principal=PRINCIPAL, idempotency_key=key, **selectors)
            with (anchor / "audit-state.lock").open("rb") as lock:
                fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
                release.set()
                with pytest.raises(AuditRunFailed, match="audit_storage_busy"):
                    future.result(timeout=10)
        finally:
            release.set()
    observed = service.get(run_id, principal=PRINCIPAL, grant=selectors["grant"])
    assert observed.execution_state == "interrupted" and observed.result is None


def _restore_authority_copy(authority):
    saved = authority.home / "restored.sqlite3"
    with authority.connection() as source, closing(sqlite3.connect(saved)) as backup:
        source.backup(backup)
    saved.chmod(0o600)
    os.replace(saved, authority.home / DB)
    authority.reset_after_restore()


def test_reset_antes_de_provisionar_mantem_saida_pelo_provisionamento(environment, tmp_path):
    from kairos_security.recovery import AuditRecovery
    from kairos_state.audit_guard import AuditRestoreUnverified

    authority, selectors, state, anchor = environment
    _restore_authority_copy(authority)
    with pytest.raises(AuditRestoreUnverified, match="restore_never_provisioned"):
        AuditRecovery(authority, state, anchor=anchor).prepare()

    service = inline_audit_service(authority, state, anchor=anchor)
    service.provision()
    revision = selectors["revision"]
    project = authority.register(tmp_path / "catalog", revision)
    grant = authority.grant(PRINCIPAL, project, revision, expires=int(time()) + 60)
    run_id = service.submit(
        principal=PRINCIPAL,
        project=project,
        revision=revision,
        grant=grant,
        idempotency_key=str(uuid4()),
    )
    assert service.get(run_id, principal=PRINCIPAL, grant=grant).execution_state == "completed"
