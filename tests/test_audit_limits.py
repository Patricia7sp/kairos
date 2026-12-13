import fcntl
import json
import os
import select
import signal
import sqlite3
import subprocess
import sys
import time
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from pathlib import Path
from threading import Event
from uuid import uuid4

import pytest
from test_audit_service import PRINCIPAL, make_audit_setup

from kairos_security import audit_process
from kairos_security.service import AuditRunFailed, AuditService
from kairos_state import connect, initialize_schema
from kairos_state.migrations import migrate
from kairos_tools.audit_store import LOCK, AuthorityDenied


def test_prazo_para_o_filho_real_antes_de_liberar_capacidade(tmp_path, monkeypatch):
    authority, selectors, state = make_audit_setup(tmp_path)
    anchor = tmp_path / "admin"
    service = AuditService(authority, state, anchor=anchor, timeout=0.2)
    real_spawn = subprocess.Popen
    runner = service._run_snapshot
    children = []

    def observe_child(*args, **kwargs):
        child = real_spawn(*args, **kwargs)
        children.append(child)
        return child

    def held_capture(*args, **kwargs):
        with (authority.home / LOCK).open("rb") as file:
            fcntl.flock(file, fcntl.LOCK_EX | fcntl.LOCK_NB)
            return runner(*args, **kwargs)

    monkeypatch.setattr(audit_process.subprocess, "Popen", observe_child)
    monkeypatch.setattr(service, "_run_snapshot", held_capture)
    key = str(uuid4())
    with pytest.raises(AuditRunFailed, match="audit_timeout"):
        service.submit(principal=PRINCIPAL, idempotency_key=key, **selectors)
    assert len(children) == 1 and children[0].poll() is not None
    run_id = service.submit(principal=PRINCIPAL, idempotency_key=key, **selectors)
    run = service.get(run_id, principal=PRINCIPAL, grant=selectors["grant"])
    assert run.execution_state == "failed" and run.policy_outcome == "unknown"
    assert run.error_code == "audit_timeout" and run.result is None
    with authority.collector_lock(recover=True) as recovered:
        assert recovered is not None


def test_produtores_em_processos_distintos_respeitam_capacidade_e_idempotencia(
    tmp_path, monkeypatch
):
    authority, selectors, state = make_audit_setup(tmp_path)
    anchor = tmp_path / "admin"
    service = AuditService(authority, state, anchor=anchor, timeout=12)
    real_spawn = subprocess.Popen
    started = Event()
    children = []
    key = str(uuid4())

    def pause_worker(args, **kwargs):
        process = real_spawn(args, **kwargs)
        if "kairos_security.audit_worker" in args:
            children.append(process)
            process.send_signal(signal.SIGSTOP)
            started.set()
        return process

    contender = """
import json
from pathlib import Path
import sys
from kairos_security.service import AuditRunFailed, AuditService
from kairos_tools.authorization import AuditAuthority
home, db, anchor = map(Path, sys.argv[1:4])
service = AuditService(AuditAuthority(home), db, anchor=anchor)
request = json.loads(sys.argv[4])
same = service.submit(**request)
try:
    service.submit(**(request | {"idempotency_key": sys.argv[5]}))
except AuditRunFailed as error:
    print(json.dumps([same, str(error)]))
else:
    raise AssertionError("segundo processo ocupou a mesma vaga")
"""
    monkeypatch.setattr(audit_process.subprocess, "Popen", pause_worker)
    with ThreadPoolExecutor(max_workers=1) as pool:
        future = pool.submit(service.submit, principal=PRINCIPAL, idempotency_key=key, **selectors)
        try:
            assert started.wait(8)
            with pytest.raises(AuditRunFailed, match="audit_capacity_unavailable"):
                service.submit(principal=PRINCIPAL, idempotency_key=str(uuid4()), **selectors)
            observed = subprocess.run(
                [
                    sys.executable,
                    "-c",
                    contender,
                    str(authority.home),
                    str(state),
                    str(anchor),
                    json.dumps(dict(principal=PRINCIPAL, idempotency_key=key, **selectors)),
                    str(uuid4()),
                ],
                check=True,
                capture_output=True,
                text=True,
                timeout=8,
            )
            run_id, status = json.loads(observed.stdout)
            assert status == "audit_capacity_unavailable"
            interim = service.get(run_id, principal=PRINCIPAL, grant=selectors["grant"])
            assert interim.execution_state == "running"
        finally:
            for child in children:
                if child.poll() is None:
                    child.send_signal(signal.SIGCONT)
        assert future.result(timeout=12) == run_id
    assert (
        service.get(run_id, principal=PRINCIPAL, grant=selectors["grant"]).execution_state
        == "partial"
    )


def test_filho_retencao_da_vaga_apos_morte_do_supervisor(tmp_path):
    authority, selectors, state = make_audit_setup(tmp_path)
    anchor = tmp_path / "admin"
    worker_pid = tmp_path / "worker-pid"
    service = AuditService(authority, state, anchor=anchor)
    request = dict(principal=PRINCIPAL, idempotency_key=str(uuid4()), **selectors)
    script = """
import json
from pathlib import Path
import signal
import subprocess
import sys
from kairos_security import audit_process
from kairos_security.service import AuditService
from kairos_tools.authorization import AuditAuthority
spawn = subprocess.Popen
def pause(args, **kwargs):
    child = spawn(args, **kwargs)
    child.send_signal(signal.SIGSTOP)
    Path(sys.argv[4]).write_text(str(child.pid))
    return child
audit_process.subprocess.Popen = pause
home, db, anchor = map(Path, sys.argv[1:4])
AuditService(AuditAuthority(home), db, anchor=anchor).submit(**json.loads(sys.argv[5]))
"""
    supervisor = subprocess.Popen(
        [
            sys.executable,
            "-c",
            script,
            str(authority.home),
            str(state),
            str(anchor),
            str(worker_pid),
            json.dumps(request),
        ]
    )
    handle = None
    try:
        deadline = time.monotonic() + 10
        while (
            not worker_pid.is_file() and supervisor.poll() is None and time.monotonic() < deadline
        ):
            time.sleep(0.02)
        assert worker_pid.is_file() and supervisor.poll() is None
        handle = os.pidfd_open(int(worker_pid.read_text()))
        supervisor.kill()
        supervisor.wait(timeout=8)
        run_id = service.submit(**request)
        with pytest.raises(AuditRunFailed, match="audit_capacity_unavailable"):
            service.submit(**(request | {"idempotency_key": str(uuid4())}))
        assert service.get(run_id, principal=PRINCIPAL, grant=selectors["grant"]).ended_at is None

        signal.pidfd_send_signal(handle, signal.SIGCONT)
        assert select.select([handle], [], [], 8)[0] == [handle]
        service.submit(**(request | {"idempotency_key": str(uuid4())}))
        with closing(connect(state)) as db:
            assert (
                db.execute(
                    "SELECT execution_state FROM audit_runs WHERE id=?", (run_id,)
                ).fetchone()[0]
                == "interrupted"
            )
        run = service.get(run_id, principal=PRINCIPAL, grant=selectors["grant"])
        assert run.execution_state == "interrupted" and run.result is None
    finally:
        if supervisor.poll() is None:
            supervisor.kill()
            supervisor.wait(timeout=8)
        if handle is not None:
            if not select.select([handle], [], [], 0)[0]:
                signal.pidfd_send_signal(handle, signal.SIGKILL)
                select.select([handle], [], [], 8)
            os.close(handle)


def test_revogacao_antes_de_confirmar_timeout_encerra_o_registro(tmp_path, monkeypatch):
    authority, selectors, state = make_audit_setup(tmp_path)
    service = AuditService(authority, state, anchor=tmp_path / "admin", timeout=0.2)
    runner = service._run_snapshot
    grant = selectors["grant"]

    def time_out_then_revoke(*args, **kwargs):
        try:
            with (authority.home / LOCK).open("rb") as file:
                fcntl.flock(file, fcntl.LOCK_EX | fcntl.LOCK_NB)
                return runner(*args, **kwargs)
        finally:
            authority.revoke(grant)

    monkeypatch.setattr(service, "_run_snapshot", time_out_then_revoke)
    key = str(uuid4())
    with pytest.raises(AuthorityDenied):
        service.submit(principal=PRINCIPAL, idempotency_key=key, **selectors)
    renewed = authority.grant(
        PRINCIPAL, selectors["project"], selectors["revision"], expires=int(time.time()) + 120
    )
    run_id = service.submit(
        principal=PRINCIPAL, idempotency_key=key, **(selectors | {"grant": renewed})
    )
    run = service.get(run_id, principal=PRINCIPAL, grant=renewed)
    assert run.execution_state == "failed" and run.error_code == "authority_denied"
    assert run.ended_at is not None and run.result is None


def test_pai_e_filho_usam_mesma_custodia_com_caminho_relativo(tmp_path, monkeypatch):
    authority, selectors, state = make_audit_setup(tmp_path)
    monkeypatch.chdir(tmp_path)
    service = AuditService(authority, state.relative_to(tmp_path), anchor=Path("admin"))
    run = service.submit(principal=PRINCIPAL, idempotency_key=str(uuid4()), **selectors)
    assert (
        service.get(run, principal=PRINCIPAL, grant=selectors["grant"]).execution_state == "partial"
    )


def test_cancelamento_persistido_vence_timeout_do_filho(tmp_path, monkeypatch):
    authority, selectors, state = make_audit_setup(tmp_path)
    service = AuditService(authority, state, anchor=tmp_path / "admin", timeout=0.2)
    runner = service._run_snapshot
    request = dict(principal=PRINCIPAL, idempotency_key=str(uuid4()), **selectors)

    def timeout_after_cancel(*args, **kwargs):
        run_id = service.submit(**request)
        service.cancel(run_id, principal=PRINCIPAL, grant=selectors["grant"])
        with (authority.home / LOCK).open("rb") as file:
            fcntl.flock(file, fcntl.LOCK_EX | fcntl.LOCK_NB)
            return runner(*args, **kwargs)

    monkeypatch.setattr(service, "_run_snapshot", timeout_after_cancel)
    run_id = service.submit(**request)
    result = service.get(run_id, principal=PRINCIPAL, grant=selectors["grant"])
    assert result.execution_state == "cancelled" and result.cancel_requested_at is not None
    assert result.error_code is None and result.result is None


def test_migracao_v16_conserva_linhas_e_protecao_do_selo(tmp_path):
    authority, selectors, current = make_audit_setup(tmp_path)
    service = AuditService(authority, current, anchor=tmp_path / "admin")
    run_id = service.submit(principal=PRINCIPAL, idempotency_key=str(uuid4()), **selectors)
    older = tmp_path / "v16.db"
    with closing(connect(older)) as db:
        migrate(db, target=16)
        db.create_function("kairos_audit_writer", 0, lambda: 1)
        db.execute("ATTACH DATABASE ? AS current", (str(current),))
        with db:
            db.execute("INSERT INTO audit_runs SELECT * FROM current.audit_runs")
            db.execute("INSERT INTO audit_state_guard SELECT * FROM current.audit_state_guard")
        db.execute("DETACH DATABASE current")
        initialize_schema(db)
    with closing(connect(older)) as migrated, closing(connect(current)) as original:
        assert migrated.execute("SELECT * FROM audit_runs WHERE id=?", (run_id,)).fetchone() == (
            original.execute("SELECT * FROM audit_runs WHERE id=?", (run_id,)).fetchone()
        )
        assert migrated.execute("SELECT * FROM audit_state_guard").fetchone() == (
            original.execute("SELECT * FROM audit_state_guard").fetchone()
        )
        with pytest.raises(sqlite3.OperationalError, match="kairos_audit_writer"):
            migrated.execute("DELETE FROM audit_runs WHERE id=?", (run_id,))


#: Embrulha o coletor real: repassa stdin, FD e código de saída e, no modo
#: ``strip``, remove só ``findings`` do resultado — um coletor que voltou a
#: emitir a saída anterior à identificação de achados (E1.7).
_FINDINGS_FILTER = r"""
import json, subprocess, sys

mode, marker, *collector = sys.argv[1:]
child = subprocess.run(
    collector, stdin=sys.stdin, stdout=subprocess.PIPE, pass_fds=(int(collector[-1]),)
)
payload = json.loads(child.stdout)
result = payload.get("result")
with open(marker, "w") as file:
    file.write(json.dumps(isinstance(result, dict) and "findings" in result))
if mode == "strip" and isinstance(result, dict):
    result.pop("findings", None)
sys.stdout.write(json.dumps(payload))
sys.exit(child.returncode)
"""


@pytest.mark.parametrize("mode", ["keep", "strip"])
def test_coletor_novo_sem_findings_e_recusado_pelo_pai(tmp_path, monkeypatch, mode):
    authority, selectors, state = make_audit_setup(tmp_path)
    service = AuditService(authority, state, anchor=tmp_path / "admin")
    real_spawn = subprocess.Popen
    marker = tmp_path / "findings-presentes"

    def filtered_collector(args, **kwargs):
        assert "kairos_security.audit_worker" in args
        return real_spawn(
            [sys.executable, "-c", _FINDINGS_FILTER, mode, str(marker), *args], **kwargs
        )

    monkeypatch.setattr(audit_process.subprocess, "Popen", filtered_collector)
    key = str(uuid4())
    if mode == "keep":
        run_id = service.submit(principal=PRINCIPAL, idempotency_key=key, **selectors)
        run = service.get(run_id, principal=PRINCIPAL, grant=selectors["grant"])
        assert run.execution_state == "partial" and "findings" in run.result
    else:
        # A saída nova do coletor é validada estrita: sem ``findings``, nada é
        # gravado como resultado — a tolerância é só para relatórios persistidos.
        with pytest.raises(AuditRunFailed, match="invalid_result"):
            service.submit(principal=PRINCIPAL, idempotency_key=key, **selectors)
        run_id = service.submit(principal=PRINCIPAL, idempotency_key=key, **selectors)
        run = service.get(run_id, principal=PRINCIPAL, grant=selectors["grant"])
        assert run.error_code == "invalid_result" and run.result is None
    assert json.loads(marker.read_text()) is True, "a saída real do coletor traz findings"
