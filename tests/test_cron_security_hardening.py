"""Revisão do E1.7: vias genéricas, mutações críticas e bordas do monitor.

Cada teste trava um comportamento que a revisão independente mostrou que
podia mudar sem quebrar a suíte anterior.
"""

import pytest
import test_cron_security_monitor as base
from fastapi.testclient import TestClient
from test_audit_service import PRINCIPAL
from test_cron_security_monitor import (
    CHECKS,
    run_with,
)

from kairos_cron.jobs import JobStore
from kairos_cron.security_monitor import (
    AuditActivationRequired,
    evaluate_audit_change,
)
from kairos_security import audit_process
from kairos_security import snapshot as scanner
from kairos_security.models import Severity
from kairos_web.server import SESSION_TOKEN, TOKEN_HEADER, app

#: Fixture da suíte do monitor, reaproveitada (exportação, autoridade e serviço reais).
audit = base.audit

PROJECT = "0b8c1a7e-1f2d-4c3b-8a9e-7d6c5b4a3f21"
REVISION = "a" * 40
SECURITY_MONITOR = {
    "type": "security_audit",
    "principal": PRINCIPAL,
    "project": PROJECT,
    "revision": REVISION,
    "profile": "snapshot_static",
}


def _result(findings, counts=None):
    total = {s.value: 0 for s in Severity}
    for item in findings:
        total[item["severity"]] += 1
    return {
        "profile_version": 1,
        "policy_version": 2,
        "threshold": "high",
        "coverage_complete": True,
        "checks": [
            {
                "id": cid,
                "state": "completed",
                "error": None,
                "detector_version": scanner.DETECTOR_VERSIONS.get(cid),
            }
            for cid in CHECKS
        ],
        "counts": counts if counts is not None else total,
        "findings": findings,
    }


def _ref(i, severity="low"):
    return {"ref": f"{i:032x}", "severity": severity, "check": "snapshot_sast", "rule": None}


# -- 1. vias genéricas não criam nem convertem monitor de auditoria ----------


def test_jobstore_create_recusa_monitor_de_auditoria_sem_autorizacao(tmp_path):
    store = JobStore(tmp_path)
    with pytest.raises(AuditActivationRequired):
        store.create(
            name="x",
            prompt="x",
            schedule={"kind": "interval", "minutes": 60},
            monitor=dict(SECURITY_MONITOR),
        )
    with pytest.raises(AuditActivationRequired):
        store.create(
            name="x",
            prompt="x",
            schedule={"kind": "interval", "minutes": 60},
            monitor=dict(SECURITY_MONITOR),
            paused=True,
        )
    assert store.list() == []


def test_api_post_recusa_monitor_de_auditoria(tmp_path, app_state_patcher):
    app_state_patcher.set(app.state, "kairos_home", tmp_path)
    client = TestClient(app, headers={TOKEN_HEADER: SESSION_TOKEN})
    response = client.post(
        "/api/cron/jobs",
        json={
            "name": "x",
            "prompt": "x",
            "schedule": {"kind": "interval", "minutes": 60},
            "monitor": dict(SECURITY_MONITOR),
        },
    )
    assert response.status_code == 422
    assert JobStore(tmp_path).list() == []


def test_api_put_monitor_nao_troca_o_tipo_para_auditoria(tmp_path, app_state_patcher):
    app_state_patcher.set(app.state, "kairos_home", tmp_path)
    store = JobStore(tmp_path)
    job = store.create(name="x", prompt="x", schedule={"kind": "interval", "minutes": 60})
    client = TestClient(app, headers={TOKEN_HEADER: SESSION_TOKEN})
    url = f"/api/cron/jobs/{job['id']}/monitor"
    for body in ({"type": "security_audit"}, {"type": "security_audit", "script": "/bin/true"}):
        assert client.put(url, json=body).status_code == 422
    assert "monitor" not in store.get(job["id"]) or store.get(job["id"])["monitor"] is None


# -- 4. identificação coerente com as contagens e resultados antigos -------------------------


def test_identificacao_vazia_com_contagem_positiva_nao_resolve():
    base = evaluate_audit_change(None, run_with([("a", "high")])).summary
    run = run_with([("b", "high")])
    run.result["findings"] = []
    change = evaluate_audit_change(base, run)
    assert change.resolved == {} and change.summary.counts == (("high", 1),)


def test_resultado_antigo_sem_identificacao_valida_na_leitura():
    legacy = _result([])
    del legacy["findings"]
    audit_process.validate_audit_result(legacy, legacy=True)
    with pytest.raises(audit_process.AuditProcessFailed):
        audit_process.validate_audit_result(legacy)
