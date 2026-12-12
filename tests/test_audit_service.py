import asyncio
import json
import sqlite3
import subprocess
import time
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from dataclasses import asdict
from threading import Event
from uuid import uuid4

import pytest
from test_security_snapshot import MARKER, ORIGIN, SECRET, register, request

from kairos_runtime.projects import export_project
from kairos_security import snapshot as scanner
from kairos_security.audit_worker import AuditProcessCancelled, collect_snapshot
from kairos_security.service import AuditService
from kairos_state import connect, initialize_schema
from kairos_state.migrations import migrate
from kairos_state.repositories.audits import AuditRunRepository
from kairos_tools.authorization import BIND_RUNTIME_PROJECT, AuthorityDenied, require

PRINCIPAL = "web:operador"


def make_audit_setup(tmp_path):
    authority, selectors, _ = register(
        tmp_path,
        {f"{MARKER}.py": f'API_KEY = "{SECRET}"\n'.encode(), "invalid.py": b"\xff"},
    )
    state = tmp_path / "live" / "state.db"
    with closing(connect(state)) as db:
        initialize_schema(db)
    (tmp_path / "admin").mkdir(mode=0o700)
    audit_service(authority, state).provision()
    return authority, selectors, state


def audit_service(authority, state):
    return inline_audit_service(authority, state, anchor=authority.home.parent / "admin")


def inline_audit_service(authority, state, *, anchor):
    service = AuditService(authority, state, anchor=anchor)
    service._run_snapshot = inline_snapshot
    return service


def inline_snapshot(
    authority, *, principal, project, revision, grant, scope, checkpoint, task=None, **_runner
):
    path, anchor, run_id = checkpoint
    runs = AuditRunRepository(path, anchor, authority.home)

    def observe_cancel():
        with authority.snapshot_access(principal, project, revision, grant, task=task) as current:
            require(current == scope)
            if runs.cancel_requested(run_id):
                raise AuditProcessCancelled()

    return collect_snapshot(
        authority,
        principal=principal,
        project=project,
        revision=revision,
        grant=grant,
        scope=scope,
        checkpoint=observe_cancel,
        task=task,
    )


@pytest.fixture
def setup(tmp_path):
    return make_audit_setup(tmp_path)


def test_despacho_persiste_resultado_sanitizado_com_cobertura_parcial(setup):
    from kairos_web.audit_authority import dispatch_audit_run

    authority, selectors, state = setup
    service = audit_service(authority, state)
    run_id = asyncio.run(
        dispatch_audit_run(
            request({**selectors, "idempotency_key": str(uuid4())}),
            service=service,
            origin=ORIGIN,
            action="submit",
        )
    )
    result = asyncio.run(
        dispatch_audit_run(
            request({"run_id": run_id, "grant": selectors["grant"]}),
            service=audit_service(authority, state),
            origin=ORIGIN,
            action="get",
        )
    )
    assert result.project == selectors["project"] and result.revision == selectors["revision"]
    assert result.execution_state == "partial" and result.policy_outcome == "fail"
    assert result.started_at <= result.ended_at
    assert result.result["counts"]["high"] + result.result["counts"]["critical"] > 0
    assert not result.result["coverage_complete"]
    assert any(check["error"] == "read_error" for check in result.result["checks"])
    with closing(connect(state)) as db:
        saved = "\n".join(db.iterdump())
    for secret in (SECRET, MARKER, selectors["grant"]):
        assert secret not in json.dumps(asdict(result))
        assert secret not in saved


def test_repeticao_concorrente_devolve_mesma_referencia_sem_reexecutar(setup, monkeypatch):
    authority, selectors, state = setup
    service = audit_service(authority, state)
    key = str(uuid4())
    capture = authority.capture
    entered = Event()
    finish = Event()
    calls = []

    def controlled_capture(*args, **kwargs):
        calls.append(None)
        entered.set()
        assert finish.wait(5)
        capture(*args, **kwargs)

    monkeypatch.setattr(authority, "capture", controlled_capture)
    with ThreadPoolExecutor(max_workers=2) as pool:
        future = pool.submit(service.submit, principal=PRINCIPAL, idempotency_key=key, **selectors)
        try:
            assert entered.wait(5)
            run_id = service.submit(principal=PRINCIPAL, idempotency_key=key, **selectors)
            pending = service.get(run_id, principal=PRINCIPAL, grant=selectors["grant"])
            assert pending.execution_state == "running"
            assert pending.ended_at is None and pending.result is None
        finally:
            finish.set()
        assert future.result(timeout=5) == run_id
    assert len(calls) == 1


def test_leitura_respeita_principal_grant_vigente_e_acao(setup):
    authority, selectors, state = setup
    service = audit_service(authority, state)
    key = str(uuid4())
    grant = selectors["grant"]
    run_id = service.submit(principal=PRINCIPAL, idempotency_key=key, **selectors)

    def issue(principal, **kwargs):
        return authority.grant(
            principal,
            selectors["project"],
            selectors["revision"],
            expires=int(time.time()) + 120,
            **kwargs,
        )

    with pytest.raises(AuthorityDenied):
        service.get(run_id, principal="outro", grant=issue("outro"))
    with pytest.raises(AuthorityDenied):
        service.get(
            run_id, principal=PRINCIPAL, grant=issue(PRINCIPAL, action=BIND_RUNTIME_PROJECT)
        )
    authority.revoke(grant)
    with pytest.raises(AuthorityDenied):
        service.get(run_id, principal=PRINCIPAL, grant=grant)
    with pytest.raises(AuthorityDenied):
        service.submit(principal=PRINCIPAL, idempotency_key=key, **selectors)
    renewed = issue(PRINCIPAL)
    assert service.get(run_id, principal=PRINCIPAL, grant=renewed).id == run_id
    assert (
        service.submit(principal=PRINCIPAL, idempotency_key=key, **(selectors | {"grant": renewed}))
        == run_id
    )


def test_falha_na_analise_fica_registrada_sem_texto_bruto(setup, monkeypatch, caplog):
    from kairos_security.service import AuditRunFailed

    authority, selectors, state = setup
    service = audit_service(authority, state)
    key = str(uuid4())

    def fail(_snapshot):
        raise OSError(MARKER)

    monkeypatch.setattr(scanner, "audit_snapshot", fail)
    with pytest.raises(AuditRunFailed, match="audit_execution_failed"):
        service.submit(principal=PRINCIPAL, idempotency_key=key, **selectors)
    run_id = service.submit(principal=PRINCIPAL, idempotency_key=key, **selectors)
    run = service.get(run_id, principal=PRINCIPAL, grant=selectors["grant"])
    assert run.execution_state == "failed" and run.policy_outcome == "unknown"
    assert run.error_code == "audit_execution_failed" and run.result is None
    assert any(record.audit_error == "audit_execution_failed" for record in caplog.records)
    assert MARKER not in caplog.text and MARKER not in repr(run)


def test_mesma_chave_para_outra_revisao_autorizada_conflita(setup, tmp_path):
    from kairos_state.repositories.audits import AuditRequestConflict

    authority, selectors, state = setup
    repo, catalog = tmp_path / "repo", tmp_path / "catalog"
    subprocess.run(
        [
            "git",
            "-C",
            str(repo),
            "-c",
            "user.name=Fixture",
            "-c",
            "user.email=fixture@example.invalid",
            "commit",
            "--allow-empty",
            "-qm",
            "nova revisão",
        ],
        check=True,
    )
    revision = export_project(repo, "HEAD", catalog)["revision"]
    project = authority.register(catalog, revision)
    assert project == selectors["project"]
    grant = authority.grant(PRINCIPAL, project, revision, expires=int(time.time()) + 120)
    service = audit_service(authority, state)
    key = str(uuid4())
    run_id = service.submit(principal=PRINCIPAL, idempotency_key=key, **selectors)
    with pytest.raises(AuditRequestConflict):
        service.submit(
            principal=PRINCIPAL,
            idempotency_key=key,
            project=project,
            revision=revision,
            grant=grant,
        )
    assert service.get(run_id, principal=PRINCIPAL, grant=selectors["grant"]).revision != revision


def test_falha_ao_confirmar_resultado_exige_referencia_sem_repetir_coleta(setup, monkeypatch):
    from kairos_security.service import AuditRunFailed

    authority, selectors, state = setup
    service = audit_service(authority, state)
    key = str(uuid4())
    with closing(connect(state)) as db, db:
        db.execute(
            """CREATE TRIGGER falha_de_confirmacao BEFORE UPDATE ON audit_runs
            BEGIN SELECT RAISE(ABORT, 'falha sintética'); END"""
        )
    with pytest.raises(AuditRunFailed, match="audit_storage_failed"):
        service.submit(principal=PRINCIPAL, idempotency_key=key, **selectors)

    def deny_capture(*_args, **_kwargs):
        pytest.fail("uma execução com efeito incerto não pode ser repetida")

    monkeypatch.setattr(authority, "capture", deny_capture)
    with closing(connect(state)) as db, db:
        db.execute("DROP TRIGGER falha_de_confirmacao")
    run_id = audit_service(authority, state).submit(
        principal=PRINCIPAL, idempotency_key=key, **selectors
    )
    run = service.get(run_id, principal=PRINCIPAL, grant=selectors["grant"])
    assert run.execution_state == "interrupted" and run.ended_at is not None
    assert run.result is None and run.policy_outcome == "unknown"


def test_banco_indisponivel_impede_captura(setup, tmp_path, monkeypatch):
    from kairos_security.service import AuditRunFailed

    authority, selectors, _ = setup
    missing = tmp_path / "indisponivel" / "state.db"

    def deny_capture(*_args, **_kwargs):
        pytest.fail("a captura começou sem admissão durável")

    monkeypatch.setattr(authority, "capture", deny_capture)
    with pytest.raises(AuditRunFailed, match="audit_restore_unverified"):
        audit_service(authority, missing).submit(
            principal=PRINCIPAL, idempotency_key=str(uuid4()), **selectors
        )
    assert not missing.exists()


def test_revogacao_durante_coleta_impede_devolver_referencia(setup, monkeypatch):
    authority, selectors, state = setup
    audit = scanner.audit_snapshot
    service = audit_service(authority, state)
    key = str(uuid4())

    def audit_after_revocation(snapshot):
        authority.revoke(selectors["grant"])
        return audit(snapshot)

    monkeypatch.setattr(scanner, "audit_snapshot", audit_after_revocation)
    with pytest.raises(AuthorityDenied):
        service.submit(principal=PRINCIPAL, idempotency_key=key, **selectors)
    renewed = authority.grant(
        PRINCIPAL, selectors["project"], selectors["revision"], expires=int(time.time()) + 120
    )
    run_id = service.submit(
        principal=PRINCIPAL, idempotency_key=key, **(selectors | {"grant": renewed})
    )
    run = service.get(run_id, principal=PRINCIPAL, grant=renewed)
    assert run.ended_at is not None and run.error_code == "authority_denied"
    assert run.result is None


def test_migracao_de_v13_e_backup_preservam_a_execucao_sem_ativar_copia(tmp_path):
    from kairos_security.service import AuditRunFailed

    authority, selectors, _ = register(tmp_path, {"example.py": b"value = 42\n"})
    previous = tmp_path / "live" / "previous.db"
    restored = tmp_path / "other" / "restored.db"
    restored.parent.mkdir()
    (tmp_path / "admin").mkdir(mode=0o700)
    with closing(connect(previous)) as db:
        migrate(db, target=13)
        initialize_schema(db)
    service = audit_service(authority, previous)
    service.provision()
    run_id = service.submit(principal=PRINCIPAL, idempotency_key=str(uuid4()), **selectors)
    with closing(connect(previous)) as db, closing(sqlite3.connect(restored)) as copy:
        db.backup(copy)
        assert copy.execute("SELECT id FROM audit_runs").fetchone()[0] == run_id
    with pytest.raises(AuditRunFailed, match="audit_restore_unverified"):
        audit_service(authority, restored).get(
            run_id, principal=PRINCIPAL, grant=selectors["grant"]
        )


def test_troca_de_geracao_bloqueia_reuso_da_chave(setup):
    from kairos_state.repositories.audits import AuditRequestConflict

    authority, selectors, state = setup
    service = audit_service(authority, state)
    key = str(uuid4())
    run_id = service.submit(principal=PRINCIPAL, idempotency_key=key, **selectors)
    authority.invalidate_policy()
    renewed = authority.grant(
        PRINCIPAL, selectors["project"], selectors["revision"], expires=int(time.time()) + 120
    )
    with pytest.raises(AuditRequestConflict):
        service.submit(principal=PRINCIPAL, idempotency_key=key, **(selectors | {"grant": renewed}))
    with pytest.raises(AuthorityDenied):
        service.get(run_id, principal=PRINCIPAL, grant=renewed)
