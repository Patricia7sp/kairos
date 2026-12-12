import asyncio
import json
import subprocess
import sys
import time
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from threading import Event
from uuid import uuid4

import pytest
from test_audit_service import PRINCIPAL, audit_service, make_audit_setup
from test_security_snapshot import ORIGIN, request

from kairos_security import snapshot as scanner
from kairos_state import connect, initialize_schema
from kairos_state.migrations import migrate
from kairos_tools.audit_store import COLLECTOR_LOCK
from kairos_tools.authorization import VIEW_ASSISTANT_PROJECT, AuthorityDenied
from kairos_web.audit_authority import dispatch_audit_run


@pytest.fixture
def audit_setup(tmp_path):
    return make_audit_setup(tmp_path)


def test_cancelamento_so_encerra_depois_que_o_coletor_para(audit_setup, monkeypatch):
    authority, selectors, state = audit_setup
    service = audit_service(authority, state)
    scanner_started = Event()
    finish = Event()
    audit = scanner.audit_snapshot
    key = str(uuid4())

    def pause(snapshot):
        scanner_started.set()
        assert finish.wait(10)
        return audit(snapshot)

    monkeypatch.setattr(scanner, "audit_snapshot", pause)
    with ThreadPoolExecutor(max_workers=2) as pool:
        future = pool.submit(service.submit, principal=PRINCIPAL, idempotency_key=key, **selectors)
        try:
            assert scanner_started.wait(10)
            run_id = service.submit(principal=PRINCIPAL, idempotency_key=key, **selectors)
            other_grant = authority.grant(
                PRINCIPAL,
                selectors["project"],
                selectors["revision"],
                expires=int(time.time()) + 60,
                action=VIEW_ASSISTANT_PROJECT,
            )
            with pytest.raises(AuthorityDenied):
                service.cancel(run_id, principal=PRINCIPAL, grant=other_grant)

            grant = selectors["grant"]
            asyncio.run(
                dispatch_audit_run(
                    request({"run_id": run_id, "grant": grant}),
                    service=service,
                    origin=ORIGIN,
                    action="cancel",
                )
            )
            pending = service.get(run_id, principal=PRINCIPAL, grant=grant)
            assert pending.execution_state == "running" and pending.ended_at is None
            assert pending.cancel_requested_at is not None
            service.cancel(run_id, principal=PRINCIPAL, grant=grant)
        finally:
            finish.set()
        assert future.result(timeout=10) == run_id
    result = service.get(run_id, principal=PRINCIPAL, grant=grant)
    assert result.execution_state == "cancelled" and result.policy_outcome == "unknown"
    assert result.cancel_requested_at == pending.cancel_requested_at
    assert result.ended_at >= result.cancel_requested_at and result.result is None


def test_morte_do_coletor_reconcilia_sem_recomecar(audit_setup, tmp_path, monkeypatch):
    authority, selectors, state = audit_setup
    signal_file = tmp_path / "coletor-pronto"
    key = str(uuid4())
    parameters = json.dumps({"principal": PRINCIPAL, "idempotency_key": key, **selectors})
    script = """
import json
import signal
import sys
from pathlib import Path

sys.path.insert(0, "tests")
from test_audit_service import inline_audit_service
from kairos_security import snapshot
from kairos_tools.authorization import AuditAuthority

def wait_in_detector(_):
    Path(sys.argv[3]).touch()
    while True:
        signal.pause()

snapshot.audit_snapshot = wait_in_detector
authority = AuditAuthority(Path(sys.argv[1]))
anchor = authority.home.parent / "admin"
inline_audit_service(authority, Path(sys.argv[2]), anchor=anchor).submit(**json.loads(sys.argv[4]))
"""
    service = audit_service(authority, state)
    process = subprocess.Popen(
        [
            sys.executable,
            "-c",
            script,
            str(authority.home),
            str(state),
            str(signal_file),
            parameters,
        ],
    )
    try:
        deadline = time.monotonic() + 15
        while not signal_file.exists() and process.poll() is None and time.monotonic() < deadline:
            time.sleep(0.02)
        assert signal_file.is_file() and process.poll() is None
        run_id = service.submit(principal=PRINCIPAL, idempotency_key=key, **selectors)
        active = service.get(run_id, principal=PRINCIPAL, grant=selectors["grant"])
        assert active.execution_state == "running" and active.ended_at is None
        service.cancel(run_id, principal=PRINCIPAL, grant=selectors["grant"])
    finally:
        if process.poll() is None:
            process.kill()
        process.wait(timeout=10)

    def deny_replay(*_args, **_kwargs):
        pytest.fail("a recuperação não pode executar outra coleta")

    monkeypatch.setattr(authority, "capture", deny_replay)
    reopened = audit_service(authority, state)
    assert reopened.submit(principal=PRINCIPAL, idempotency_key=key, **selectors) == run_id
    result = reopened.get(run_id, principal=PRINCIPAL, grant=selectors["grant"])
    assert result.execution_state == "interrupted" and result.policy_outcome == "unknown"
    assert result.error_code == "audit_interrupted" and result.result is None
    assert result.ended_at >= result.cancel_requested_at >= result.started_at


def test_cancelamento_durante_captura_impede_iniciar_detector(audit_setup, monkeypatch):
    authority, selectors, state = audit_setup
    service = audit_service(authority, state)
    key = str(uuid4())
    capture = authority.capture
    entered = Event()
    finish = Event()

    def pause(*args, **kwargs):
        capture(*args, **kwargs)
        entered.set()
        assert finish.wait(10)

    def deny_detector(_snapshot):
        pytest.fail("o detector iniciou depois do pedido de cancelamento")

    monkeypatch.setattr(authority, "capture", pause)
    monkeypatch.setattr(scanner, "audit_snapshot", deny_detector)
    with ThreadPoolExecutor(max_workers=2) as pool:
        future = pool.submit(service.submit, principal=PRINCIPAL, idempotency_key=key, **selectors)
        try:
            assert entered.wait(10)
            run_id = service.submit(principal=PRINCIPAL, idempotency_key=key, **selectors)
            service.cancel(run_id, principal=PRINCIPAL, grant=selectors["grant"])
        finally:
            finish.set()
        assert future.result(timeout=10) == run_id

    original = service.get(run_id, principal=PRINCIPAL, grant=selectors["grant"])
    assert original.execution_state == "cancelled" and original.result is None
    service.cancel(run_id, principal=PRINCIPAL, grant=selectors["grant"])
    assert service.get(run_id, principal=PRINCIPAL, grant=selectors["grant"]) == original


def test_trava_substituida_nao_comprova_inatividade(audit_setup, monkeypatch):
    authority, selectors, state = audit_setup
    key = str(uuid4())
    service = audit_service(authority, state)

    def stop(_snapshot):
        raise KeyboardInterrupt

    monkeypatch.setattr(scanner, "audit_snapshot", stop)
    with pytest.raises(KeyboardInterrupt):
        service.submit(principal=PRINCIPAL, idempotency_key=key, **selectors)

    lock = authority.home / COLLECTOR_LOCK
    lock.rename(authority.home / "trava-anterior")
    lock.touch(mode=0o600)
    run_id = service.submit(principal=PRINCIPAL, idempotency_key=key, **selectors)
    assert service.get(run_id, principal=PRINCIPAL, grant=selectors["grant"]).ended_at is None


def test_migracao_conserva_resultado_e_nao_inventa_supervisao_anterior(audit_setup, tmp_path):
    authority, selectors, state = audit_setup
    service = audit_service(authority, state)
    completed = service.submit(principal=PRINCIPAL, idempotency_key=str(uuid4()), **selectors)
    grant = selectors["grant"]
    expected = service.get(completed, principal=PRINCIPAL, grant=grant)
    prior = tmp_path / "older.db"
    outstanding = "run_" + uuid4().hex + uuid4().hex

    with closing(connect(prior)) as db:
        migrate(db, target=14)
        with db:
            db.execute("ATTACH DATABASE ? AS current", (str(state),))
            db.execute(
                """INSERT INTO audit_runs
                SELECT id,principal,project,revision,profile,idempotency_key,scope_digest,started_at,
                    ended_at,execution_state,policy_outcome,result_json,error_code
                FROM current.audit_runs WHERE id=?""",
                (completed,),
            )
            db.execute(
                """INSERT INTO audit_runs
                SELECT ?,principal,project,revision,profile,?,scope_digest,started_at,
                    NULL,'running','unknown',NULL,NULL FROM audit_runs WHERE id=?""",
                (outstanding, str(uuid4()), completed),
            )
        db.execute("DETACH DATABASE current")
        initialize_schema(db)
        old = db.execute(
            "SELECT execution_state, collector_inode, result_json FROM audit_runs WHERE id=?",
            (completed,),
        ).fetchone()
        pending = db.execute(
            "SELECT execution_state, collector_inode, ended_at FROM audit_runs WHERE id=?",
            (outstanding,),
        ).fetchone()
    assert tuple(old) == (expected.execution_state, None, json.dumps(expected.result))
    assert tuple(pending) == ("running", None, None)


@pytest.mark.parametrize("start", [0, 14, 16])
def test_migracao_nao_anexa_temp_e_conexao_segue_elegivel_ao_memo(tmp_path, start):
    from kairos_state.repositories.skill_record_memo import observe_database_stamp

    with closing(connect(tmp_path / "state.db")) as db:
        migrate(db, target=start)
        initialize_schema(db)
        assert [row[1] for row in db.execute("PRAGMA database_list")] == ["main"]
        db.execute("BEGIN")
        try:
            assert observe_database_stamp(db).eligible
        finally:
            db.rollback()


def test_migracao_17_preserva_o_pedido_de_cancelamento(tmp_path):
    with closing(connect(tmp_path / "state.db")) as db:
        migrate(db, target=16)
        db.create_function("kairos_audit_writer", 0, lambda: 1)
        with db:
            db.execute(
                """INSERT INTO audit_runs(id,principal,project,revision,profile,idempotency_key,
                scope_digest,started_at,ended_at,execution_state,policy_outcome,collector_device,
                collector_inode,cancel_requested_at) VALUES ('run_a','p','proj','r',
                'snapshot_static','k','d',1.0,3.0,'cancelled','unknown',5,6,2.0)"""
            )
        migrate(db)
        row = db.execute(
            "SELECT execution_state,collector_device,collector_inode,cancel_requested_at,ended_at "
            "FROM audit_runs WHERE id='run_a'"
        ).fetchone()
    assert tuple(row) == ("cancelled", 5, 6, 2.0, 3.0)
