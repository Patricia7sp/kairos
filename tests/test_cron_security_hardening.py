"""Revisão do E1.7: vias genéricas, mutações críticas e bordas do monitor.

Cada teste trava um comportamento que a revisão independente mostrou que
podia mudar sem quebrar a suíte anterior.
"""

import pytest
import test_cron_security_monitor as base
from fastapi.testclient import TestClient
from test_audit_service import PRINCIPAL

from kairos_cron.jobs import JobStore
from kairos_cron.security_monitor import (
    AuditActivationRequired,
)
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
