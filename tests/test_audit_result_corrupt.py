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


def assert_no_marker_in_logs(caplog, *values):
    """Confere o ``LogRecord`` inteiro, inclusive os atributos de ``extra``."""
    for record in caplog.records:
        dumped = repr(vars(record)) + record.getMessage()
        for value in (MARKER, *values):
            assert value not in dumped, record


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
    response = audit.call("open_proof", {"run_id": current["run_id"]})
    assert response == DENIED
    assert MARKER not in repr(response)


def _tamper_projection(audit, transform):
    import json

    with audit.authority.connection(write=True) as db:
        for row in db.execute("SELECT id,projection FROM audit_proofs").fetchall():
            db.execute(
                "UPDATE audit_proofs SET projection=? WHERE id=?",
                (json.dumps(transform(json.loads(row["projection"]))), row["id"]),
            )


def _first_finding(projection, field, value):
    projection["findings"][0][field] = value
    return projection


def _applied_reason(projection):
    for finding in projection["findings"]:
        if "applied_exception" in finding:
            finding["applied_exception"]["reason_code"] = MARKER
    return projection


PROJECTION_TAMPERING = {
    "rule": lambda p: _first_finding(p, "rule", MARKER),
    "location": lambda p: _first_finding(p, "location", MARKER),
    "checks": lambda p: p | {"checks": [{"check_id": MARKER, "state": "completed", "error": None}]},
    "counts": lambda p: p | {"counts": p["counts"] | {"critical": MARKER}},
    "execution_state": lambda p: p | {"execution_state": MARKER},
    "reason_code": _applied_reason,
    "sem_findings": lambda p: {k: v for k, v in p.items() if k != "findings"},
    "objeto_vazio": lambda p: {},
    "findings_texto": lambda p: p | {"findings": MARKER},
    "findings_inteiro": lambda p: p | {"findings": [1]},
}


@pytest.mark.parametrize("kind", sorted(PROJECTION_TAMPERING))
def test_proof_projection_outside_the_contract_is_denied_without_content(tmp_path, caplog, kind):
    from test_audit_exception_authority import DENIED, Harness

    audit = Harness(tmp_path)
    audit.approved()
    current = audit.call("observe")
    assert current["applied_exception_ids"], "o cenário precisa de exceção aplicada"
    _tamper_projection(audit, PROJECTION_TAMPERING[kind])
    caplog.set_level(logging.DEBUG)
    response = audit.call("open_proof", {"run_id": current["run_id"]})
    assert response == DENIED
    assert MARKER not in repr(response)
    assert_no_marker_in_logs(caplog)
