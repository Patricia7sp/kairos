"""E1.5 + E1.7: identificação sanitizada por achado no resultado da AuditRun.

O resultado persistido traz, por achado, um digest do fingerprint escopado ao
projeto, a severidade, o check e o código da regra — sem caminho, trecho ou
segredo — para o monitor do cron comparar achado a achado.
"""

import json
import re
from contextlib import closing
from dataclasses import asdict
from uuid import uuid4

from test_audit_service import PRINCIPAL, audit_service, make_audit_setup
from test_security_snapshot import MARKER, SECRET, register

from kairos_security import audit_process
from kairos_security.audit_worker import MAX_FINDING_REFS
from kairos_security.models import Severity
from kairos_security.service import AuditService
from kairos_state import connect, initialize_schema


def _submit(service, selectors):
    run_id = service.submit(principal=PRINCIPAL, idempotency_key=str(uuid4()), **selectors)
    return service.get(run_id, principal=PRINCIPAL, grant=selectors["grant"])


def test_resultado_identifica_achados_sem_caminho_nem_conteudo(tmp_path):
    authority, selectors, state = make_audit_setup(tmp_path)
    run = _submit(audit_service(authority, state), selectors)
    refs = run.result["findings"]
    assert refs, "o setup tem um segredo: precisa haver achado identificado"
    assert sum(run.result["counts"].values()) >= len(refs)
    for item in refs:
        assert set(item) == {"ref", "severity", "check", "rule"}
        assert re.fullmatch(r"[a-f0-9]{32}", item["ref"])
        assert item["severity"] in {s.value for s in Severity}
        assert item["check"] in {"snapshot_secrets", "snapshot_sast"}
        assert item["rule"] is None or re.fullmatch(r"[A-Z][A-Z0-9-]{0,31}", item["rule"])
    assert len({item["ref"] for item in refs}) == len(refs)
    persisted = json.dumps(asdict(run))
    with closing(connect(state)) as db:
        persisted += "\n".join(db.iterdump())
    for leaked in (SECRET, MARKER, "arquivo:", f"{MARKER}.py", selectors["grant"]):
        assert leaked not in persisted


def test_mesmo_achado_tem_a_mesma_ref_em_outra_execucao(tmp_path):
    authority, selectors, state = make_audit_setup(tmp_path)
    first = _submit(audit_service(authority, state), selectors)
    second = _submit(audit_service(authority, state), selectors)
    assert first.id != second.id
    assert first.result["findings"] == second.result["findings"]


def test_processo_real_aceita_e_persiste_a_identificacao(tmp_path):
    """Sem o atalho em processo: o filho real emite e o pai valida o contrato."""
    authority, selectors, _ = register(tmp_path, {"cfg.py": f'API_KEY = "{SECRET}"\n'.encode()})
    state = tmp_path / "live" / "state.db"
    with closing(connect(state)) as db:
        initialize_schema(db)
    anchor = tmp_path / "admin"
    anchor.mkdir(mode=0o700)
    AuditService(authority, state, anchor=anchor).provision()
    run = _submit(AuditService(authority, state, anchor=anchor), selectors)
    assert run.execution_state == "completed"
    assert "snapshot_secrets" in {item["check"] for item in run.result["findings"]}
    assert SECRET not in json.dumps(run.result)


def test_identificacao_no_teto_cabe_no_limite_do_resultado():
    """O teto de achados identificados e o limite de saída do filho andam juntos."""
    result = {
        "profile_version": 1,
        "policy_version": 2,
        "threshold": "high",
        "coverage_complete": True,
        "checks": [
            {
                "id": cid,
                "state": "completed",
                "error": "detector_unavailable",
                "detector_version": 1,
            }
            for cid in ("snapshot_inventory", "snapshot_secrets", "snapshot_sast")
        ],
        "counts": {s.value: 2**31 - 1 for s in Severity},
        "findings": [
            {
                "ref": f"{i:032x}",
                "severity": "critical",
                "check": "snapshot_secrets",
                "rule": "R" * 32,
            }
            for i in range(MAX_FINDING_REFS)
        ],
    }
    payload = {
        "status": "ok",
        "execution_state": "completed",
        "policy_outcome": "fail",
        "result": result,
    }
    assert len(json.dumps(payload, separators=(",", ":"))) < audit_process.RESULT_LIMIT
