"""3ª revisão do E1.7: teto da espera, ativação presa ao grant, estado
corrompido isolado, início da espera e mutações sobreviventes."""

import asyncio
import hashlib
import json
import time
from datetime import timedelta

import pytest
import test_cron_security_monitor as base
from test_audit_service import PRINCIPAL
from test_cron_security_hardening import _result
from test_cron_security_monitor import NOW, Service, create_job, make_due, tick

from kairos_cron.jobs import JobStore
from kairos_cron.scheduler import Scheduler
from kairos_cron.security_monitor import (
    MAX_STALL_SECONDS,
    activate_security_audit_job,
    activation_record,
    security_status,
    stall_after_seconds,
)
from kairos_security import audit_process
from kairos_security.events import load_security_events
from kairos_security.policy import AUDIT_POLICY_VERSION

#: Fixture da suíte do monitor (exportação, autoridade e serviço reais).
audit = base.audit


def activated(audit):
    store, job = create_job(audit)
    activate_security_audit_job(store, audit.authority, job["id"], grant=audit.selectors["grant"])
    return store, job


def codes(audit, code):
    return [e["reason"] for e in load_security_events(audit.home).events if e["code"] == code]


def corrupt(store, job_id, **fields):
    document = json.loads(store.path.read_text())
    for item in document["jobs"]:
        if item["id"] == job_id:
            for key, value in fields.items():
                if key == "activated_at":
                    item["monitor_state"]["activation"]["activated_at"] = value
                else:
                    item["monitor_state"][key] = value
    store.path.write_text(json.dumps(document))


# -- 1. teto da espera com limite superior ------------------------------------


@pytest.mark.parametrize(
    ("schedule", "expected"),
    [
        pytest.param({"kind": "interval", "minutes": 10}, 3600, id="minimo-1h"),
        pytest.param({"kind": "interval", "minutes": 60}, 7200, id="duas-cadencias"),
        pytest.param({"kind": "cron", "expr": "0 6 * * *"}, 86400, id="diaria-limitada"),
        pytest.param({"kind": "cron", "expr": "0 5 * * 1"}, 86400, id="semanal-limitada"),
        pytest.param({"kind": "cron", "expr": "0 5 1 * *"}, 86400, id="mensal-limitada"),
    ],
)
def test_teto_da_espera_tem_minimo_e_maximo(schedule, expected):
    assert MAX_STALL_SECONDS == 86400
    assert stall_after_seconds(schedule, NOW) == expected


# -- 2. ativação presa ao grant autorizado -----------------------------------


def test_troca_de_grant_exige_nova_ativacao(audit):
    store, job = activated(audit)
    llm = Service()
    make_due(store, job["id"], NOW)
    tick(audit, llm, NOW)
    assert security_status(store.get(job["id"]))["summary"]["failure"] is None
    submits = len(audit.service.submits)
    audit.authority.revoke(audit.selectors["grant"])
    renewed = audit.authority.grant(
        PRINCIPAL,
        audit.selectors["project"],
        audit.selectors["revision"],
        expires=int(time.time()) + 120,
    )
    for hour in (1, 2):
        moment = NOW + timedelta(hours=hour)
        make_due(store, job["id"], moment)
        tick(audit, llm, moment)
    status = security_status(store.get(job["id"]))
    assert status["summary"]["failure"] == "audit_activation_stale"
    assert len(audit.service.submits) == submits  # nada coletado com o grant novo
    assert len(llm.envelopes) == 1  # alerta uma vez
    activate_security_audit_job(store, audit.authority, job["id"], grant=renewed)
    later = NOW + timedelta(hours=3)
    make_due(store, job["id"], later)
    tick(audit, llm, later)
    assert security_status(store.get(job["id"]))["summary"]["failure"] is None


def test_grant_ativado_vigente_vence_um_grant_mais_novo(audit):
    store, job = activated(audit)
    audit.authority.grant(
        PRINCIPAL,
        audit.selectors["project"],
        audit.selectors["revision"],
        expires=int(time.time()) + 600,  # expira depois do ativado: viria primeiro
    )
    make_due(store, job["id"], NOW)
    tick(audit, Service(), NOW)
    assert security_status(store.get(job["id"]))["summary"]["failure"] is None


# -- 3. estado corrompido é erro do job, isolado ------------------------------


@pytest.mark.parametrize(
    "fields",
    [
        pytest.param({"pending_since": "não é data"}, id="pending_since"),
        pytest.param({"pending_since": "2026-12-01T06:00:00"}, id="pending_since-sem-fuso"),
        pytest.param({"last_checked_at": "ontem"}, id="last_checked_at"),
        pytest.param({"activated_at": "agora"}, id="activated_at"),
    ],
)
def test_estado_corrompido_isola_o_job_e_o_tick_segue(audit, fields):
    store, broken = activated(audit)
    _, healthy = activated(audit)
    corrupt(store, broken["id"], **fields)
    assert {job["id"] for job in store.list()} == {broken["id"], healthy["id"]}
    for job_id in (broken["id"], healthy["id"]):
        make_due(store, job_id, NOW)
    llm = Service()
    report = asyncio.run(Scheduler(audit.home, llm, audit_backend=audit.backend).tick(now=NOW))
    # Só o alerta do estado ilegível (uma vez); o job são não mudou: sem alerta.
    assert report["source_errors"] == 1 and len(llm.envelopes) == 1
    assert "audit_state_invalid" in llm.envelopes[0].content
    assert security_status(store.get(healthy["id"]))["summary"]["policy_outcome"] == "pass"
    status = security_status(store.get(broken["id"]))
    assert status["state_error"] == "audit_state_invalid"
    assert len(audit.service.submits) == 1  # só o job são coletou
    assert codes(audit, "audit.collection_failed") == ["state_invalid"]
    # A agenda do job corrompido avança: o erro não se repete a cada minuto.
    assert store.get(broken["id"])["next_run_at"] > NOW.isoformat()
    store.set_paused(broken["id"], True)  # pausar sempre funciona
    assert store.get(broken["id"])["paused"]


# -- 4. a espera conta desde a primeira ocorrência sem coleta ----------------


def test_espera_com_ocorrencias_puladas_conta_desde_a_primeira(audit):
    store, job = activated(audit)
    first = NOW - timedelta(minutes=90)
    make_due(store, job["id"], first)  # 1 ocorrência pulada antes do tick
    with audit.authority.collector_lock(recover=True, descriptor=True) as lease:
        assert lease is not None
        tick(audit, Service(), NOW)
    status = security_status(store.get(job["id"]))
    assert status["last_outcome"] == "pending" and status["missed_occurrences"] == 1
    assert status["pending_since"] == first.isoformat()
    assert status["delay_seconds"] == 90 * 60


# -- 5. mutações sobreviventes ----------------------------------------------


def test_retomada_autorizada_exige_o_registro_de_ativacao(audit):
    store, job = create_job(audit)
    with pytest.raises(ValueError, match="registro"):
        store.set_paused(job["id"], False, authorized=True)
    assert store.get(job["id"])["paused"]


def test_registro_de_ativacao_nao_expoe_o_grant_nem_um_digest_simples():
    grant = "gr_" + "ab12" * 16
    record = activation_record(grant, NOW)
    text = json.dumps(record)
    secret = grant.removeprefix("gr_")
    for piece in (grant, secret, secret[:16], secret[-16:]):
        assert piece not in text
    for plain in (grant, secret):
        assert record["grant_digest"] != hashlib.sha256(plain.encode()).hexdigest()
    other = activation_record("gr_" + "cd34" * 16, NOW)
    assert other["grant_digest"] != record["grant_digest"]


def test_modo_legado_recusa_versao_futura():
    future = _result([])
    future["policy_version"] = AUDIT_POLICY_VERSION + 1
    with pytest.raises(audit_process.AuditProcessFailed):
        audit_process.validate_audit_result(future, legacy=True)


def test_pausar_job_ja_pausado_nao_repete_o_evento(audit):
    store, job = activated(audit)
    store.set_paused(job["id"], True)
    store.set_paused(job["id"], True)
    assert codes(audit, "audit.monitor_changed") == ["activated", "paused"]


def test_jobstore_le_documento_com_um_estado_corrompido(audit):
    store, job = activated(audit)
    corrupt(store, job["id"], pending_since="lixo")
    assert JobStore(audit.home).get(job["id"])["id"] == job["id"]
