"""Revisão do E1.7: vias genéricas, mutações críticas e bordas do monitor.

Cada teste trava um comportamento que a revisão independente mostrou que
podia mudar sem quebrar a suíte anterior.
"""

import asyncio
import hashlib
import time
from datetime import UTC, datetime, timedelta

import pytest
import test_cron_security_monitor as base
from fastapi.testclient import TestClient
from test_audit_service import PRINCIPAL
from test_cron_security_monitor import (
    CHECKS,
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
from kairos_cron.scheduler import Scheduler
from kairos_cron.security_monitor import (
    AuditActivationRequired,
    activate_security_audit_job,
    create_security_audit_job,
    evaluate_audit_change,
    occurrence_key,
    security_status,
)
from kairos_security import audit_process
from kairos_security import snapshot as scanner
from kairos_security.audit_worker import MAX_FINDING_REFS, finding_refs
from kairos_security.models import Severity
from kairos_tools.authorization import AuthorityDenied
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


# -- 2. mutações em pontos críticos ----------------------------------------


def test_ativacao_revalida_o_grant(audit):
    store, job = create_job(audit)
    other = audit.authority.grant(
        "outro",
        audit.selectors["project"],
        audit.selectors["revision"],
        expires=int(time.time()) + 120,
    )
    with pytest.raises(AuthorityDenied):
        activate_security_audit_job(store, audit.authority, job["id"], grant=other)
    audit.authority.revoke(audit.selectors["grant"])
    with pytest.raises(AuthorityDenied):
        activate_security_audit_job(
            store, audit.authority, job["id"], grant=audit.selectors["grant"]
        )
    assert store.get(job["id"])["paused"]


def _bump_policy(run, version):
    run.result["policy_version"] = version
    return run


def test_base_de_politica_trocada_alerta_e_nao_resolve():
    # Execução persistida sob a política anterior; a atual usa a vigente.
    base = evaluate_audit_change(None, _bump_policy(run_with([("a", "high")]), 1)).summary
    change = evaluate_audit_change(base, run_with([]))
    assert change.alert and "policy_changed" in change.reasons
    assert change.resolved == {} and change.summary.counts == (("high", 1),)


def test_perda_de_cobertura_degrada_a_politica_e_alerta():
    base = evaluate_audit_change(None, report()).summary
    assert base.policy_outcome == "pass"
    change = evaluate_audit_change(base, report(failed=("snapshot_sast",)))
    assert "policy_degraded" in change.reasons and "coverage_lost" in change.reasons


def test_primeira_execucao_parcial_alerta_cobertura_incompleta():
    change = evaluate_audit_change(None, report(failed=("snapshot_sast",)))
    assert change.alert and change.reasons == ("coverage_incomplete",)


def test_resultado_com_cobertura_incoerente_e_falha():
    run = run_with([("a", "high")])
    run.result["coverage_complete"] = False
    change = evaluate_audit_change(None, run)
    assert change.failure == "invalid_result" and change.alert


def test_ref_escopada_ao_projeto_e_distinta_do_fingerprint():
    found = report([finding("A", Severity.HIGH)])
    first = finding_refs(found, "projeto-1")
    second = finding_refs(found, "projeto-2")
    assert first[0]["ref"] != second[0]["ref"]
    raw = found.findings[0].fingerprint
    assert first[0]["ref"] not in raw
    assert first[0]["ref"] != hashlib.sha256(raw.encode()).hexdigest()[:32]


def test_ref_por_ocorrencia_preserva_cada_severidade():
    same = [finding("A", Severity.LOW), finding("A", Severity.CRITICAL)]
    refs = finding_refs(report(same), "projeto")
    assert sorted(item["severity"] for item in refs) == ["critical", "low"]
    assert len({item["ref"] for item in refs}) == 2


def test_ref_respeita_o_teto_e_o_padrao_da_regra():
    many = [finding(f"R{i}", Severity.LOW, line=i + 1) for i in range(MAX_FINDING_REFS)]
    assert len(finding_refs(report(many), "p")) == MAX_FINDING_REFS
    extra = [*many, finding("EXTRA", Severity.LOW, line=999)]
    assert finding_refs(report(extra), "p") is None
    odd = finding_refs(report([finding("regra minúscula", Severity.LOW)]), "p")
    assert odd[0]["rule"] is None
    assert finding_refs(report([finding("SEC-SRC-001", Severity.LOW)]), "p")[0]["rule"] == (
        "SEC-SRC-001"
    )


@pytest.mark.parametrize(
    "result",
    [
        pytest.param(_result([_ref(1), _ref(1)]), id="duplicada"),
        pytest.param(_result([_ref(2), _ref(1)]), id="fora-de-ordem"),
        pytest.param(
            _result([_ref(1), _ref(2)], counts={s.value: 0 for s in Severity} | {"low": 1}),
            id="mais-refs-que-contagem",
        ),
        pytest.param(
            _result([], counts={s.value: 0 for s in Severity} | {"high": 2}),
            id="menos-refs-que-contagem",
        ),
        pytest.param(_result([_ref(i) for i in range(MAX_FINDING_REFS + 1)]), id="acima-do-teto"),
    ],
)
def test_pai_recusa_identificacao_incoerente(result):
    with pytest.raises(audit_process.AuditProcessFailed, match="invalid_result"):
        audit_process.validate_audit_result(result)


def test_pai_aceita_identificacao_coerente_e_nula():
    audit_process.validate_audit_result(_result([_ref(1), _ref(2, "high")]))
    capped = _result([])
    capped["findings"] = None
    capped["counts"]["low"] = 3
    audit_process.validate_audit_result(capped)


# -- 3. not_applicable no lugar de completed não resolve sem alerta ---------


def test_check_que_vira_nao_aplicavel_nao_resolve_sem_alerta():
    base = evaluate_audit_change(None, run_with([("a", "high")])).summary
    run = run_with([])
    run.result["checks"][2]["state"] = "not_applicable"
    change = evaluate_audit_change(base, run)
    assert change.alert and "coverage_lost" in change.reasons
    assert change.resolved == {} and change.summary.counts == (("high", 1),)


def test_execucao_nao_concluida_nao_resolve():
    base = evaluate_audit_change(None, run_with([("a", "high")])).summary
    run = run_with([])
    run.execution_state = "partial"
    change = evaluate_audit_change(base, run)
    assert change.resolved == {} and change.summary.counts == (("high", 1),)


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


# -- 5. limite de ocorrências não se aplica ao monitor de auditoria ---------


def test_limite_de_ocorrencias_e_recusado(audit):
    store = JobStore(audit.home)
    with pytest.raises(ValueError, match="limite"):
        create_security_audit_job(
            store,
            audit.authority,
            principal=PRINCIPAL,
            name="x",
            delivery={"target": "telegram:operadora"},
            schedule={"kind": "interval", "minutes": 60},
            times=3,
            **audit.selectors,
        )
    assert store.list() == []


def test_limite_e_recusado_antes_de_consultar_a_autoridade(audit):
    with pytest.raises(ValueError, match="limite"):
        create_security_audit_job(
            JobStore(audit.home),
            audit.authority,
            principal=PRINCIPAL,
            name="x",
            delivery={"target": "telegram:operadora"},
            schedule={"kind": "interval", "minutes": 60},
            times=3,
            **(audit.selectors | {"grant": "gr_" + "0" * 64}),
        )


def test_jobstore_recusa_limite_mesmo_autorizado(tmp_path):
    store = JobStore(tmp_path)
    with pytest.raises(ValueError, match="limite"):
        store.create(
            name="x",
            prompt="x",
            schedule={"kind": "interval", "minutes": 60},
            monitor=dict(SECURITY_MONITOR),
            paused=True,
            authorized=True,
            times=3,
        )
    assert store.list() == []


# -- 6. processo Web recusa abrir a autoridade -------------------------------


def _forbid_local_composition(monkeypatch):
    """O processo Web nunca compõe o AuditService nem abre a autoridade local."""
    from kairos_security import audit_composition

    def forbidden(*_args, **_kwargs):
        raise AssertionError("o processo Web tentou abrir a autoridade local")

    monkeypatch.setattr(audit_composition, "configured_audit_service", forbidden)


def test_scheduler_do_processo_web_nao_abre_a_autoridade_local(audit, monkeypatch, tmp_path):
    _forbid_local_composition(monkeypatch)
    anchor = tmp_path / "ancora-web"
    anchor.mkdir(mode=0o700)
    monkeypatch.setenv("KAIROS_PROJECT_AUTHORITY_HOME", str(audit.authority.home))
    monkeypatch.setenv("KAIROS_AUDIT_ANCHOR", str(anchor))
    store, job = create_job(audit)
    activate_security_audit_job(store, audit.authority, job["id"], grant=audit.selectors["grant"])
    make_due(store, job["id"], NOW)
    asyncio.run(Scheduler(audit.home, Service(), audit_process="web").tick(now=NOW))
    status = security_status(store.get(job["id"]))
    # Sem broker no socket de runtime: indisponível, mesmo com as variáveis aqui.
    assert status["summary"]["failure"] == "audit_unavailable"
    assert audit.service.submits == []


def test_lifespan_web_compoe_o_scheduler_como_processo_web(audit, monkeypatch, tmp_path):
    from fastapi import FastAPI

    from kairos_web import server

    _forbid_local_composition(monkeypatch)
    anchor = tmp_path / "ancora-web"
    anchor.mkdir(mode=0o700)
    monkeypatch.setenv("KAIROS_PROJECT_AUTHORITY_HOME", str(audit.authority.home))
    monkeypatch.setenv("KAIROS_AUDIT_ANCHOR", str(anchor))
    store, job = create_job(audit)
    activate_security_audit_job(store, audit.authority, job["id"], grant=audit.selectors["grant"])
    make_due(store, job["id"], datetime.now(UTC) - timedelta(minutes=1))
    llm = Service()
    monkeypatch.setattr(server, "build_interaction_service", lambda _home: llm)
    llm.aclose = lambda: asyncio.sleep(0)

    async def run():
        application = FastAPI()
        application.state.kairos_home = audit.home
        async with server._lifespan(application):
            for _ in range(200):
                state = store.get(job["id"]).get("monitor_state") or {}
                if state.get("summary"):
                    break
                await asyncio.sleep(0.05)

    asyncio.run(run())
    status = security_status(store.get(job["id"]))
    assert status["summary"]["failure"] == "audit_unavailable"
    assert audit.service.submits == []


# -- 7. capacidade -------------------------------------


def test_coleta_em_curso_nao_avanca_a_agenda(audit, monkeypatch):
    store, job = create_job(audit)
    activate_security_audit_job(store, audit.authority, job["id"], grant=audit.selectors["grant"])
    make_due(store, job["id"], NOW)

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
    # Outro detentor segura a vaga: a execução continua `running`.
    with audit.authority.collector_lock(recover=True, descriptor=True) as lease:
        assert lease is not None
        tick(audit, llm, NOW)
    after = store.get(job["id"])
    assert after["next_run_at"] == NOW.isoformat()
    assert security_status(after)["last_outcome"] == "pending"
    assert llm.envelopes == []


def test_sem_vaga_para_nova_ocorrencia_nao_vira_falso_alerta(audit):
    """Coleta mais longa que o intervalo: a ocorrência seguinte espera a vaga."""
    store, job = create_job(audit)
    activate_security_audit_job(store, audit.authority, job["id"], grant=audit.selectors["grant"])
    make_due(store, job["id"], NOW)
    llm = Service()
    tick(audit, llm, NOW)
    baseline = security_status(store.get(job["id"]))["summary"]
    later = NOW + timedelta(hours=1)
    make_due(store, job["id"], later)
    with audit.authority.collector_lock(recover=True, descriptor=True) as lease:
        assert lease is not None
        tick(audit, llm, later)
    after = store.get(job["id"])
    status = security_status(after)
    assert status["last_outcome"] == "pending" and status["summary"] == baseline
    assert after["next_run_at"] == later.isoformat() and llm.envelopes == []
    tick(audit, llm, later)  # vaga livre: coleta a mesma ocorrência
    assert security_status(store.get(job["id"]))["last_outcome"] == "no_change"


def test_composicao_declarada_web_continua_recusando():
    """A recusa da fábrica segue valendo para quem chamá-la como processo Web."""
    from pathlib import Path

    from kairos_security.audit_composition import (
        AuditCompositionRefused,
        configured_audit_service,
    )

    with pytest.raises(AuditCompositionRefused, match="audit_unavailable_web_process"):
        configured_audit_service(Path("/estado/state.db"), process="web")
