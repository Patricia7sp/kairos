"""Resultado de auditoria corrompido no SQLite: fail closed, tipado e sem vazamento."""

from __future__ import annotations

import logging
import sqlite3
from contextlib import closing
from uuid import uuid4

import pytest
from test_audit_service import PRINCIPAL, audit_service, make_audit_setup

from kairos_security.service import AuditRunFailed

MARKER = "CONTEUDO-CORROMPIDO-7d1e"
CORRUPTIONS = {
    "json_truncado": f'{{"coverage_complete": true, "segredo": "{MARKER}"',
    "lista_no_lugar_de_objeto": f'["{MARKER}"]',
    "escalar_no_lugar_de_objeto": f'"{MARKER}"',
    "nulo_json": "null",
    "bytes_nao_utf8": MARKER.encode() + b"\xff\xfe{",
}


def _corrupt(db_path, run_id, value):
    with closing(sqlite3.connect(db_path)) as db, db:
        db.create_function("kairos_audit_writer", 0, lambda: 1)
        updated = db.execute(
            "UPDATE audit_runs SET result_json=? WHERE id=?", (value, run_id)
        ).rowcount
    assert updated == 1


def _finished_run(tmp_path):
    authority, selectors, state = make_audit_setup(tmp_path)
    service = audit_service(authority, state)
    run_id = service.submit(principal=PRINCIPAL, idempotency_key=str(uuid4()), **selectors)
    before = service.get(run_id, principal=PRINCIPAL, grant=selectors["grant"])
    assert before.result is not None, "o cenário precisa de um resultado gravado"
    return service, selectors, state, run_id


@pytest.mark.parametrize("kind", sorted(CORRUPTIONS))
def test_get_projects_a_corrupt_result_as_failed_without_content(tmp_path, caplog, kind):
    service, selectors, state, run_id = _finished_run(tmp_path)
    _corrupt(state, run_id, CORRUPTIONS[kind])
    caplog.set_level(logging.DEBUG)
    run = service.get(run_id, principal=PRINCIPAL, grant=selectors["grant"])
    assert (run.execution_state, run.policy_outcome) == ("failed", "unknown")
    assert run.result is None
    assert run.error_code == "audit_result_corrupt"
    assert run.id == run_id
    for text in (caplog.text, repr(run)):
        assert MARKER not in text
        assert str(tmp_path) not in text


def test_undecodable_text_column_is_a_typed_failure(tmp_path, caplog):
    service, selectors, state, run_id = _finished_run(tmp_path)
    with closing(sqlite3.connect(state)) as db, db:
        db.create_function("kairos_audit_writer", 0, lambda: 1)
        db.execute(
            "UPDATE audit_runs SET result_json=CAST(? AS TEXT) WHERE id=?",
            (MARKER.encode() + b"\xff", run_id),
        )
    caplog.set_level(logging.DEBUG)
    with pytest.raises(AuditRunFailed) as failed:
        service.get(run_id, principal=PRINCIPAL, grant=selectors["grant"])
    assert str(failed.value) in {"audit_result_corrupt", "audit_storage_failed"}
    assert MARKER not in caplog.text


def test_task_status_of_a_corrupt_result_is_failed_with_typed_cause(tmp_path):
    from task_support import make_delegation

    delegation = make_delegation(tmp_path)
    child = delegation.delegate()
    with delegation.db() as db, db:
        db.create_function("kairos_audit_writer", 0, lambda: 1)
        db.execute(
            "UPDATE audit_runs SET result_json=? WHERE id=?",
            (CORRUPTIONS["lista_no_lugar_de_objeto"], child.audit_run_id),
        )
    status = delegation.service.status(
        child.id, principal=PRINCIPAL, grant=delegation.selectors["grant"]
    )
    assert (status.state, status.cause) == ("failed", "audit_result_corrupt")
    assert status.execution_state == "failed"
    assert MARKER not in repr(status)


# -- prova de exceção (E1.4b): projeção e vínculos gravados ------------------------

PROOF_CORRUPTIONS = {
    "json_truncado": f'{{"version": 2, "findings": ["{MARKER}"',
    "lista_no_lugar_de_objeto": f'["{MARKER}"]',
    "bytes_nao_utf8": MARKER.encode() + b"\xff",
}


def _rewrite(audit, table, column, value):
    with audit.authority.connection(write=True) as db:
        db.execute(f"UPDATE {table} SET {column}=?", (value,))  # noqa: S608 - nomes fixos do teste


@pytest.mark.parametrize("kind", sorted(PROOF_CORRUPTIONS))
def test_corrupt_proof_projection_is_denied_not_raised(tmp_path, caplog, kind):
    from test_audit_exception_authority import DENIED, Harness

    audit = Harness(tmp_path)
    proof, _, _ = audit.approved()
    pending_proof = audit.call("observe")
    pending = audit.call("prepare", audit.prepare_data(pending_proof))
    caplog.set_level(logging.DEBUG)
    _rewrite(audit, "audit_proofs", "projection", PROOF_CORRUPTIONS[kind])
    assert audit.call("open_proof", {"run_id": proof["run_id"]}) == DENIED
    assert audit.call("prepare", audit.prepare_data(pending_proof)) == DENIED
    assert audit.call("confirm", {"intent_ref": pending["intent_ref"]}) == DENIED
    assert MARKER not in caplog.text


@pytest.mark.parametrize("value", ["[1, 2", f'{{"x": "{MARKER}"}}'])
def test_corrupt_applied_ids_history_is_denied_not_raised(tmp_path, value):
    from test_audit_exception_authority import DENIED, Harness

    audit = Harness(tmp_path)
    audit.approved()
    current = audit.call("observe")
    _rewrite(audit, "audit_assessments", "applied_ids", value)
    assert audit.call("open_proof", {"run_id": current["run_id"]}) == DENIED
