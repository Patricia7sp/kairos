"""2ª revisão do E1.7: espera sem teto, troca de monitor, ativação registrada,
leitura de resultados antigos, ordinal estável e mutações sobreviventes."""

import json
from datetime import timedelta

import pytest
import test_cron_security_monitor as base
from fastapi.testclient import TestClient
from test_audit_service import PRINCIPAL
from test_cron_security_hardening import SECURITY_MONITOR, _result
from test_cron_security_monitor import (
    NOW,
    Service,
    create_job,
    finding,
    make_due,
    report,
    run_with,
    tick,
)

from kairos_cron.jobs import JobStore
from kairos_cron.security_monitor import (
    AuditActivationRequired,
    AuditBackend,
    activate_security_audit_job,
    activation_record,
    collect_audit,
    evaluate_audit_change,
    occurrence_key,
    security_status,
)
from kairos_security import audit_process
from kairos_security.audit_worker import finding_refs
from kairos_security.events import load_security_events
from kairos_security.models import Severity
from kairos_security.service import AuditRunFailed
from kairos_web.server import SESSION_TOKEN, TOKEN_HEADER, app

#: Fixture da suíte do monitor (exportação, autoridade e serviço reais).
audit = base.audit


def activated(audit):
    store, job = create_job(audit)
    activate_security_audit_job(store, audit.authority, job["id"], grant=audit.selectors["grant"])
    return store, job


def codes(audit):
    return [(e["code"], e["reason"]) for e in load_security_events(audit.home).events]


# -- 1. espera com teto -------------------------------------------------------


def test_espera_por_vaga_tem_teto_alerta_uma_vez_e_normaliza(audit):
    store, job = activated(audit)
    llm = Service()
    with audit.authority.collector_lock(recover=True, descriptor=True) as lease:
        assert lease is not None
        for hour in range(5):
            moment = NOW + timedelta(hours=hour)
            make_due(store, job["id"], moment)
            tick(audit, llm, moment)
            status = security_status(store.get(job["id"]))
            assert status["delay_seconds"] == hour * 3600
            if hour <= 2:  # teto: max(2 intervalos, 1 h) = 2 h
                assert status["last_outcome"] == "pending" and llm.envelopes == []
        assert status["summary"]["failure"] == "audit_collection_stalled"
        assert len(llm.envelopes) == 1  # um alerta no episódio, não um por tick
        assert "collection_failed" in llm.envelopes[0].content
    assert codes(audit) == [
        ("audit.monitor_changed", "activated"),
        ("audit.collection_failed", "collection_stalled"),
    ]
    after = NOW + timedelta(hours=5)
    make_due(store, job["id"], after)
    tick(audit, llm, after)
    status = security_status(store.get(job["id"]))
    assert status["summary"]["failure"] is None and status["pending_since"] is None
    assert len(llm.envelopes) == 2 and "collection_recovered" in llm.envelopes[1].content


def test_execucao_presa_em_running_tambem_tem_teto(audit, monkeypatch):
    store, job = activated(audit)

    class Dies(BaseException):
        pass

    def die(*_args, **_kwargs):
        raise Dies()

    capture = audit.authority.capture
    monkeypatch.setattr(audit.authority, "capture", die)
    with pytest.raises(Dies):
        audit.service.service.submit(
            principal=PRINCIPAL,
            idempotency_key=occurrence_key(job["id"], NOW.isoformat()),
            **audit.selectors,
        )
    monkeypatch.setattr(audit.authority, "capture", capture)
    llm = Service()
    with audit.authority.collector_lock(recover=True, descriptor=True) as lease:
        assert lease is not None
        for hour in (0, 1, 2, 3):
            moment = NOW + timedelta(hours=hour)
            make_due(store, job["id"], NOW)  # a mesma ocorrência continua devida
            tick(audit, llm, moment)
    status = security_status(store.get(job["id"]))
    assert status["summary"]["failure"] == "audit_collection_stalled"
    assert status["delay_seconds"] == 3 * 3600 and len(llm.envelopes) == 1


# -- 2. monitor de auditoria não é trocado nem removido pela via genérica ---


def test_api_nao_troca_nem_remove_monitor_de_auditoria(audit, app_state_patcher):
    store, job = activated(audit)
    app_state_patcher.set(app.state, "kairos_home", audit.home)
    client = TestClient(app, headers={TOKEN_HEADER: SESSION_TOKEN})
    url = f"/api/cron/jobs/{job['id']}/monitor"
    assert client.put(url, json={"type": "script", "script": "/bin/true"}).status_code == 422
    assert client.put(url, json={"type": "calendar"}).status_code == 422
    assert client.delete(url).status_code == 422
    assert store.get(job["id"])["monitor"]["type"] == "security_audit"
    assert not store.get(job["id"])["paused"]


def test_jobstore_nao_troca_nem_remove_monitor_de_auditoria(audit):
    store, job = activated(audit)
    for change in (
        lambda: store.set_monitor(job["id"], "/bin/true"),
        lambda: store.set_calendar_monitor(job["id"]),
        lambda: store.clear_monitor(job["id"]),
    ):
        with pytest.raises(AuditActivationRequired):
            change()
    assert store.get(job["id"])["monitor"]["type"] == "security_audit"


def test_ativar_pausar_e_remover_registram_evento(audit):
    store, job = activated(audit)
    store.set_paused(job["id"], True)
    store.remove(job["id"])
    reasons = [r for code, r in codes(audit) if code == "audit.monitor_changed"]
    assert reasons == ["activated", "paused", "removed"]


# -- 3. ativação registrada e exigida no tick ------------------------------


def test_ativacao_fica_registrada_e_pausar_a_apaga(audit):
    store, job = activated(audit)
    activation = security_status(store.get(job["id"]))["activation"]
    assert activation["activated_at"]
    assert audit.selectors["grant"] not in json.dumps(activation)
    store.set_paused(job["id"], True)
    assert security_status(store.get(job["id"]))["activation"] is None


def test_tick_exige_a_ativacao_registrada(audit):
    store, job = create_job(audit)
    document = json.loads(store.path.read_text())
    for item in document["jobs"]:
        if item["id"] == job["id"]:
            item.update(enabled=True, paused=False)  # contorna a ativação no arquivo
    store.path.write_text(json.dumps(document))
    make_due(store, job["id"], NOW)
    tick(audit, Service(), NOW)
    assert audit.service.submits == []
    status = security_status(store.get(job["id"]))
    assert status["summary"]["failure"] == "audit_activation_missing"


# -- 4. leitura de resultados antigos pelo monitor ---------------------------


def test_monitor_le_resultado_antigo_de_outra_versao_de_politica():
    old = run_with([("a", "high")], refs=False)
    old.result["policy_version"] = 1
    summary = evaluate_audit_change(None, old).summary
    assert summary.failure is None and summary.policy_version == 1


def test_monitor_recusa_resultado_fora_do_contrato():
    broken = run_with([("a", "high")], refs=False)
    broken.result["checks"][0]["id"] = "check_inventado"
    assert evaluate_audit_change(None, broken).failure == "invalid_result"


def test_validador_do_pai_continua_estrito_para_resultado_novo():
    current = _result([])
    current["policy_version"] = 1
    with pytest.raises(audit_process.AuditProcessFailed):
        audit_process.validate_audit_result(current)
    audit_process.validate_audit_result(current, legacy=True)


# -- 5. ordinal estável dentro do mesmo fingerprint --------------------------


def test_ordem_trocada_das_ocorrencias_nao_gera_agravado():
    low, critical = finding("A", Severity.LOW), finding("A", Severity.CRITICAL)
    first = finding_refs(report([low, critical]), "p")
    swapped = finding_refs(report([critical, low]), "p")
    assert first == swapped

    def as_run(refs):
        run = run_with([])
        run.result["findings"] = refs
        run.result["counts"] = {s.value: 0 for s in Severity} | {"low": 1, "critical": 1}
        return run

    base_summary = evaluate_audit_change(None, as_run(first)).summary
    assert not evaluate_audit_change(base_summary, as_run(swapped)).alert


# -- 6. mutações sobreviventes --------------------------------------------


def test_autorizacao_exige_o_valor_verdadeiro_e_nao_apenas_truthy(tmp_path, audit):
    store = JobStore(tmp_path)
    with pytest.raises(AuditActivationRequired):
        store.create(
            name="x",
            prompt="x",
            schedule={"kind": "interval", "minutes": 60},
            monitor=dict(SECURITY_MONITOR),
            paused=True,
            authorized="sim",
        )
    audit_store, job = create_job(audit)
    with pytest.raises(AuditActivationRequired):
        audit_store.set_paused(job["id"], False, authorized="sim")


def test_armazenamento_ocupado_e_espera_e_nao_falha(audit):
    class Busy:
        def submit(self, **_kwargs):
            raise AuditRunFailed("audit_storage_busy")

    backend = AuditBackend(authority=audit.authority, service=Busy())
    monitor = {"principal": PRINCIPAL, **{k: audit.selectors[k] for k in ("project", "revision")}}
    digest = activation_record(audit.selectors["grant"], NOW)["grant_digest"]
    key = occurrence_key("j", NOW.isoformat())
    assert collect_audit(backend, monitor, key, activation_digest=digest) == (None, None)
