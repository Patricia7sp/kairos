"""Ressalvas da E1.7-fup: estado de monitor ilegível alerta uma vez, não vaza
pela API e, ao pausar, perde a ativação."""

import asyncio
import json
from datetime import timedelta

import test_cron_security_monitor as base
from fastapi.testclient import TestClient
from test_cron_security_monitor import NOW, Service, create_job, make_due

from kairos_cron.scheduler import Scheduler
from kairos_cron.security_monitor import activate_security_audit_job
from kairos_web.server import SESSION_TOKEN, TOKEN_HEADER, app

#: Fixture da suíte do monitor (exportação, autoridade e serviço reais).
audit = base.audit
MARK = "valor-corrompido-xyz"


def corrupted(audit):
    store, job = create_job(audit)
    activate_security_audit_job(store, audit.authority, job["id"], grant=audit.selectors["grant"])
    document = json.loads(store.path.read_text())
    for item in document["jobs"]:
        if item["id"] == job["id"]:
            item["monitor_state"]["pending_since"] = MARK
    store.path.write_text(json.dumps(document))
    return store, job


def raw_state(store, job_id):
    for item in json.loads(store.path.read_text())["jobs"]:
        if item["id"] == job_id:
            return item["monitor_state"]
    raise KeyError(job_id)


def test_estado_ilegivel_alerta_o_operador_uma_vez(audit):
    store, job = corrupted(audit)
    llm = Service()
    for hour in (0, 1, 2):
        moment = NOW + timedelta(hours=hour)
        make_due(store, job["id"], moment)
        asyncio.run(Scheduler(audit.home, llm, audit_backend=audit.backend).tick(now=moment))
    assert len(llm.envelopes) == 1
    assert "audit_state_invalid" in llm.envelopes[0].content
    assert MARK not in llm.envelopes[0].content
    assert audit.service.submits == []


def test_api_nao_devolve_o_estado_bruto_de_job_corrompido(audit, app_state_patcher):
    _store, job = corrupted(audit)
    app_state_patcher.set(app.state, "kairos_home", audit.home)
    client = TestClient(app, headers={TOKEN_HEADER: SESSION_TOKEN})
    listed = client.get("/api/cron/jobs")
    monitor = client.get(f"/api/cron/jobs/{job['id']}/monitor")
    paused = client.patch(f"/api/cron/jobs/{job['id']}", json={"paused": True})
    for response in (listed, monitor, paused):
        assert response.status_code == 200 and MARK not in response.text
    entry = next(j for j in listed.json()["jobs"] if j["id"] == job["id"])
    assert entry["monitor_state"] == {"state_error": "audit_state_invalid"}
    assert monitor.json()["monitor_state"] == {"state_error": "audit_state_invalid"}


def test_pausar_job_corrompido_apaga_a_ativacao_e_preserva_o_resto(audit):
    store, job = corrupted(audit)
    store.set_paused(job["id"], True)
    state = raw_state(store, job["id"])
    assert state["activation"] is None and state["pending_since"] == MARK
    assert store.get(job["id"])["paused"]
