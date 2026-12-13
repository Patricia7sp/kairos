"""E1.7 — monitor de auditoria do cron, sem ruído e sem resolver por ausência.

A comparação pura (`evaluate_audit_change`) é exercitada com `SecurityReport`
reais (fingerprints) e o caminho do scheduler com o `AuditService`, o SQLite
de auditoria e a autoridade reais sobre uma exportação temporária.
"""

import asyncio
import json
from contextlib import closing
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace

import pytest
from test_audit_service import PRINCIPAL, audit_service
from test_security_snapshot import register

from kairos_cron.jobs import JobStore
from kairos_cron.scheduler import Scheduler
from kairos_cron.security_monitor import (
    PROPOSALS,
    AuditActivationRequired,
    AuditBackend,
    AuditFailure,
    AuditSummary,
    activate_security_audit_job,
    create_security_audit_job,
    evaluate_audit_change,
    latest_due,
    occurrence_key,
    security_status,
)
from kairos_observability.service_events import read_service_events
from kairos_security import snapshot as scanner
from kairos_security.events import load_security_events
from kairos_security.models import (
    AuditProfile,
    Category,
    CheckResult,
    CheckState,
    Finding,
    SecurityReport,
    Severity,
)
from kairos_state import connect, initialize_schema
from kairos_tools.authorization import AuthorityDenied

CHECKS = ("snapshot_inventory", "snapshot_secrets", "snapshot_sast")


def finding(ident: str, severity: Severity, *, line: int = 1) -> Finding:
    return Finding(
        id=ident,
        title=f"Achado {ident}",
        description="sintético",
        severity=severity,
        category=Category.SOURCE_CODE,
        file_path="app.py",
        line_number=line,
        detector="snapshot_sast",
        detector_version=1,
    )


def report(findings=(), *, failed=(), timestamp=1_000.0, duration=12.0) -> SecurityReport:
    checks = tuple(
        CheckResult(cid, CheckState.FAILED if cid in failed else CheckState.COMPLETED)
        for cid in CHECKS
    )
    return SecurityReport(
        target="projeto",
        target_revision="rev",
        timestamp=timestamp,
        duration_ms=duration,
        profile=AuditProfile.SNAPSHOT_STATIC,
        checks=checks,
        findings=list(findings),
    )


# -- comparação pura ---------------------------------------------------------


def test_mesmo_relatorio_com_outro_horario_e_duracao_nao_alerta():
    base = evaluate_audit_change(None, report([finding("A", Severity.MEDIUM)])).summary
    again = evaluate_audit_change(
        base, report([finding("A", Severity.MEDIUM)], timestamp=9_999.0, duration=777.0)
    )
    assert not again.alert and again.reasons == ()
    assert again.summary == base


def test_primeira_execucao_limpa_e_linha_de_base_sem_alerta():
    change = evaluate_audit_change(None, report())
    assert not change.alert
    assert change.summary.policy_outcome == "pass"


def test_achado_novo_alerta():
    base = evaluate_audit_change(None, report([finding("A", Severity.LOW)])).summary
    change = evaluate_audit_change(
        base, report([finding("A", Severity.LOW), finding("B", Severity.HIGH)])
    )
    assert change.alert and "new_finding" in change.reasons
    assert change.new == {"high": 1}


def test_achado_agravado_alerta():
    base = evaluate_audit_change(None, report([finding("A", Severity.LOW)])).summary
    change = evaluate_audit_change(base, report([finding("A", Severity.CRITICAL)]))
    assert change.alert and "aggravated_finding" in change.reasons
    assert change.aggravated == {"critical": 1}


def test_achado_reincidente_alerta_depois_de_resolvido_por_evidencia_valida():
    base = evaluate_audit_change(None, report([finding("A", Severity.HIGH)])).summary
    resolved = evaluate_audit_change(base, report())
    assert not resolved.alert and resolved.resolved == {"high": 1}
    back = evaluate_audit_change(resolved.summary, report([finding("A", Severity.HIGH)]))
    assert back.alert and "recurring_finding" in back.reasons
    assert back.recurring == {"high": 1} and back.new == {}


def test_crash_da_coleta_alerta_e_nao_resolve_achado():
    base = evaluate_audit_change(None, report([finding("A", Severity.HIGH)])).summary
    crash = evaluate_audit_change(base, AuditFailure("audit_execution_failed"))
    assert crash.alert and crash.reasons == ("collection_failed",)
    assert crash.summary.counts == base.counts and crash.resolved == {}
    # A mesma falha repetida não volta a alertar; a volta com o mesmo relatório
    # também não, e o achado continua aberto (não reaparece como "novo").
    repeat = evaluate_audit_change(crash.summary, AuditFailure("audit_execution_failed"))
    assert not repeat.alert
    recovered = evaluate_audit_change(repeat.summary, report([finding("A", Severity.HIGH)]))
    assert not recovered.alert and recovered.summary.failure is None


def test_perda_de_cobertura_alerta_e_ausencia_parcial_nao_resolve():
    base = evaluate_audit_change(None, report([finding("A", Severity.HIGH)])).summary
    partial = evaluate_audit_change(base, report([], failed=("snapshot_sast",)))
    assert partial.alert and "coverage_lost" in partial.reasons
    assert partial.resolved == {} and partial.summary.counts == base.counts
    # Cobertura recuperada com o mesmo achado: nada novo, nada resolvido.
    full = evaluate_audit_change(partial.summary, report([finding("A", Severity.HIGH)]))
    assert not full.alert and full.resolved == {}


def test_resultado_do_audit_service_por_contagem():
    def run(counts, *, state="completed", complete=True, outcome="pass"):
        return SimpleNamespace(
            profile="snapshot_static",
            execution_state=state,
            policy_outcome=outcome,
            error_code=None,
            result={
                "profile_version": 1,
                "policy_version": 2,
                "threshold": "high",
                "coverage_complete": complete,
                "checks": [
                    {
                        "id": cid,
                        "state": "completed" if complete else "failed",
                        "error": None if complete else "read_error",
                        "detector_version": scanner.DETECTOR_VERSIONS.get(cid),
                    }
                    for cid in CHECKS
                ],
                "counts": {s.value: counts.get(s.value, 0) for s in Severity},
            },
        )

    base = evaluate_audit_change(None, run({"medium": 1})).summary
    assert base.granularity == "counts"
    assert not evaluate_audit_change(base, run({"medium": 1})).alert
    more = evaluate_audit_change(base, run({"medium": 2}))
    assert more.alert and more.new == {"medium": 1}
    failed = evaluate_audit_change(
        base, run({}, state="partial", complete=False, outcome="unknown")
    )
    assert failed.alert and "coverage_lost" in failed.reasons and failed.resolved == {}


def test_resumo_persistido_ida_e_volta_estrito():
    summary = evaluate_audit_change(None, report([finding("A", Severity.HIGH)])).summary
    assert AuditSummary.from_dict(json.loads(json.dumps(summary.to_dict()))) == summary
    with pytest.raises(ValueError):
        AuditSummary.from_dict({**summary.to_dict(), "extra": 1})
    with pytest.raises(ValueError):
        AuditSummary.from_dict(replace(summary, granularity="outra").to_dict())


def test_chave_por_ocorrencia_e_estavel_e_tem_forma_aceita():
    import uuid

    dues = [f"2026-12-{day:02d}T06:00:00+00:00" for day in range(1, 8)]
    forward = [occurrence_key("job", due) for due in dues]
    # Sem estado oculto: calcular em outra ordem dá as mesmas chaves.
    backward = [occurrence_key("job", due) for due in reversed(dues)][::-1]
    assert forward == backward
    assert len(set(forward)) == len(dues)  # uma chave por ocorrência
    assert not set(forward) & {occurrence_key("outro-job", due) for due in dues}
    for key in forward:  # a forma que o AuditService aceita: UUIDv4 RFC 4122
        parsed = uuid.UUID(key)
        assert parsed.version == 4 and parsed.variant == uuid.RFC_4122 and str(parsed) == key


def test_ultima_ocorrencia_devida_de_agenda_cron_inclui_o_horario_exato():
    daily = {"kind": "cron", "expr": "0 6 * * *"}
    now = datetime(2026, 12, 4, 6, tzinfo=UTC)
    due, missed = latest_due(daily, "2026-12-01T06:00:00+00:00", now)
    assert (due, missed) == (now, 3)
    due, missed = latest_due(daily, now.isoformat(), now + timedelta(minutes=5))
    assert (due, missed) == (now, 0)


# -- integração com o AuditService real ------------------------------------

NOW = datetime(2026, 12, 1, 6, tzinfo=UTC)


class Service:
    def __init__(self):
        self.envelopes = []

    async def stream(self, envelope):
        self.envelopes.append(envelope)
        yield SimpleNamespace(kind="turn_end")


class Counting:
    """Delegação ao serviço real; conta as admissões pedidas pelo monitor."""

    def __init__(self, service):
        self.service = service
        self.submits = []

    def submit(self, **kwargs):
        self.submits.append(kwargs["idempotency_key"])
        return self.service.submit(**kwargs)

    def get(self, run_id, **kwargs):
        return self.service.get(run_id, **kwargs)


@pytest.fixture
def audit(tmp_path):
    authority, selectors, _ = register(tmp_path, {"app.py": b"print('ok')\n"})
    state = tmp_path / "live" / "state.db"
    with closing(connect(state)) as db:
        initialize_schema(db)
    (tmp_path / "admin").mkdir(mode=0o700)
    audit_service(authority, state).provision()
    home = tmp_path / "kairos"
    home.mkdir()
    service = Counting(audit_service(authority, state))
    return SimpleNamespace(
        authority=authority,
        selectors=selectors,
        home=home,
        service=service,
        backend=AuditBackend(authority=authority, service=service),
    )


def create_job(audit, **overrides):
    store = JobStore(audit.home)
    job = create_security_audit_job(
        store,
        audit.authority,
        principal=PRINCIPAL,
        name="Auditoria diária",
        delivery={"target": "telegram:operadora"},
        schedule={"kind": "interval", "minutes": 60},
        now=NOW - timedelta(hours=2),
        **{**audit.selectors, **overrides},
    )
    return store, job


def make_due(store, job_id, due):
    document = json.loads(store.path.read_text())
    for job in document["jobs"]:
        if job["id"] == job_id:
            job["next_run_at"] = due.isoformat()
    store.path.write_text(json.dumps(document))


def tick(audit, llm, now):
    return asyncio.run(Scheduler(audit.home, llm, audit_backend=audit.backend).tick(now=now))


def test_criacao_exige_grant_vigente_e_nasce_desativada(audit):
    store = JobStore(audit.home)
    with pytest.raises(AuthorityDenied):
        create_security_audit_job(
            store,
            audit.authority,
            principal="outro",
            name="x",
            delivery={"target": "telegram:operadora"},
            schedule={"kind": "interval", "minutes": 60},
            **audit.selectors,
        )
    assert store.list() == []
    store, job = create_job(audit)
    assert job["paused"] and not job["enabled"]
    assert audit.selectors["grant"] not in store.path.read_text()
    with pytest.raises(AuditActivationRequired):
        store.set_paused(job["id"], False)
    assert store.get(job["id"])["paused"]
    # Desativada: devida, mas o tick não coleta nem chama o LLM.
    make_due(store, job["id"], NOW)
    llm = Service()
    tick(audit, llm, NOW)
    assert audit.service.submits == [] and llm.envelopes == []
    activate_security_audit_job(store, audit.authority, job["id"], grant=audit.selectors["grant"])
    assert not store.get(job["id"])["paused"]


def test_propostas_nascem_desativadas_e_ampla_indisponivel_recusa(audit):
    assert all(not proposal["enabled"] for proposal in PROPOSALS.values())
    store = JobStore(audit.home)
    with pytest.raises(ValueError, match="indisponível"):
        create_security_audit_job(
            store,
            audit.authority,
            principal=PRINCIPAL,
            name="Ampla",
            delivery={"target": "telegram:operadora"},
            proposal="semanal-ampla",
            **audit.selectors,
        )
    job = create_security_audit_job(
        store,
        audit.authority,
        principal=PRINCIPAL,
        name="Leve",
        delivery={"target": "telegram:operadora"},
        proposal="diaria-leve",
        **audit.selectors,
    )
    assert job["paused"] and job["schedule"] == PROPOSALS["diaria-leve"]["schedule"]


def test_relatorio_repetido_nao_alerta_nem_chama_llm(audit):
    store, job = create_job(audit)
    activate_security_audit_job(store, audit.authority, job["id"], grant=audit.selectors["grant"])
    make_due(store, job["id"], NOW)
    llm = Service()
    tick(audit, llm, NOW)  # linha de base limpa: sem alerta
    later = NOW + timedelta(hours=1)
    make_due(store, job["id"], later)
    report_ = tick(audit, llm, later)
    assert llm.envelopes == [] and report_["suppressed"] == 1
    assert len(audit.service.submits) == 2 and len(set(audit.service.submits)) == 2
    status = security_status(store.get(job["id"]))
    assert status["last_outcome"] == "no_change" and status["summary"]["policy_outcome"] == "pass"
    assert store.history(job["id"]) == []
    codes = [e["code"] for e in read_service_events(audit.home)["events"]]
    assert codes.count("cron.no_change") == 2


def test_achado_novo_alerta_e_chama_llm_uma_vez(audit, monkeypatch):
    store, job = create_job(audit)
    activate_security_audit_job(store, audit.authority, job["id"], grant=audit.selectors["grant"])
    make_due(store, job["id"], NOW)
    llm = Service()
    tick(audit, llm, NOW)
    inspect = scanner.audit_snapshot

    def with_finding(snapshot):
        found = inspect(snapshot)
        found.findings.append(finding("NOVO", Severity.HIGH))
        return found

    monkeypatch.setattr(scanner, "audit_snapshot", with_finding)
    later = NOW + timedelta(hours=1)
    make_due(store, job["id"], later)
    tick(audit, llm, later)
    assert len(llm.envelopes) == 1
    assert "new_finding" in llm.envelopes[0].content
    assert audit.selectors["grant"] not in llm.envelopes[0].content
    status = security_status(store.get(job["id"]))
    assert status["last_outcome"] == "alert" and "new_finding" in status["last_reasons"]
    assert [e["status"] for e in store.history(job["id"])] == ["completed"]
    events = load_security_events(audit.home).events
    assert [(e["code"], e["reason"], e["result"]) for e in events] == [
        ("audit.monitor_changed", "activated", "changed"),
        ("audit.findings_changed", "new_finding", "changed"),
    ]
    assert {e["project_id"] for e in events} == {audit.selectors["project"]}


def test_crash_alerta_evento_e_nao_resolve(audit, monkeypatch):
    store, job = create_job(audit)
    activate_security_audit_job(store, audit.authority, job["id"], grant=audit.selectors["grant"])
    inspect = scanner.audit_snapshot

    def with_finding(snapshot):
        found = inspect(snapshot)
        found.findings.append(finding("A", Severity.HIGH))
        return found

    monkeypatch.setattr(scanner, "audit_snapshot", with_finding)
    make_due(store, job["id"], NOW)
    llm = Service()
    tick(audit, llm, NOW)  # primeira execução com achado: alerta
    assert len(llm.envelopes) == 1
    before = security_status(store.get(job["id"]))["summary"]["counts"]

    def crash(_snapshot):
        raise OSError("falha sintética")

    monkeypatch.setattr(scanner, "audit_snapshot", crash)
    later = NOW + timedelta(hours=1)
    make_due(store, job["id"], later)
    tick(audit, llm, later)
    assert len(llm.envelopes) == 2 and "collection_failed" in llm.envelopes[1].content
    status = security_status(store.get(job["id"]))
    assert status["summary"]["counts"] == before
    assert status["summary"]["failure"] == "audit_execution_failed"
    events = load_security_events(audit.home).events
    assert [(e["code"], e["reason"]) for e in events] == [
        ("audit.monitor_changed", "activated"),
        ("audit.findings_changed", "new_finding"),
        ("audit.collection_failed", "detector_failed"),
    ]
    # Volta com o relatório anterior: sem alerta, achado continua aberto.
    monkeypatch.setattr(scanner, "audit_snapshot", with_finding)
    again = later + timedelta(hours=1)
    make_due(store, job["id"], again)
    tick(audit, llm, again)
    assert len(llm.envelopes) == 2
    assert security_status(store.get(job["id"]))["summary"]["counts"] == before


def test_grant_revogado_vira_falha_de_coleta_sem_resolver(audit):
    store, job = create_job(audit)
    activate_security_audit_job(store, audit.authority, job["id"], grant=audit.selectors["grant"])
    make_due(store, job["id"], NOW)
    llm = Service()
    tick(audit, llm, NOW)
    audit.authority.revoke(audit.selectors["grant"])
    later = NOW + timedelta(hours=1)
    make_due(store, job["id"], later)
    tick(audit, llm, later)
    status = security_status(store.get(job["id"]))
    assert status["summary"]["failure"] == "authority_denied"
    assert len(llm.envelopes) == 1 and "collection_failed" in llm.envelopes[0].content


def test_sem_backend_configurado_falha_explicita(audit, monkeypatch):
    monkeypatch.delenv("KAIROS_AUDIT_ANCHOR", raising=False)
    store, job = create_job(audit)
    activate_security_audit_job(store, audit.authority, job["id"], grant=audit.selectors["grant"])
    make_due(store, job["id"], NOW)
    asyncio.run(Scheduler(audit.home, Service()).tick(now=NOW))
    assert security_status(store.get(job["id"]))["summary"]["failure"] == "audit_unavailable"


def test_recuperacao_apos_suspensao_sem_replay(audit):
    store, job = create_job(audit)
    activate_security_audit_job(store, audit.authority, job["id"], grant=audit.selectors["grant"])
    slept_since = NOW - timedelta(days=3, minutes=20)
    make_due(store, job["id"], slept_since)
    llm = Service()
    result = tick(audit, llm, NOW)
    assert len(audit.service.submits) == 1
    latest = slept_since + timedelta(hours=72)
    assert audit.service.submits == [occurrence_key(job["id"], latest.isoformat())]
    status = security_status(store.get(job["id"]))
    assert status["last_due_at"] == latest.isoformat()
    assert status["delay_seconds"] == int((NOW - latest).total_seconds())
    assert status["missed_occurrences"] == 72
    assert result["executed"] == 0
    # A agenda segue do presente: o mesmo instante não coleta de novo.
    tick(audit, llm, NOW + timedelta(minutes=1))
    assert len(audit.service.submits) == 1
    assert datetime.fromisoformat(store.get(job["id"])["next_run_at"]) > NOW


def test_execucao_interrompida_e_consultada_pela_mesma_chave(audit, monkeypatch):
    """Um tick que morre no meio da coleta deixa a AuditRun; o próximo consulta,
    não reinicia, e a interrupção vira alerta de falha."""
    store, job = create_job(audit)
    activate_security_audit_job(store, audit.authority, job["id"], grant=audit.selectors["grant"])
    make_due(store, job["id"], NOW)

    class Dies(BaseException):
        pass

    capture = audit.authority.capture

    def die(*args, **kwargs):
        raise Dies()

    monkeypatch.setattr(audit.authority, "capture", die)
    with pytest.raises(Dies):
        # O tick morre com a execução ainda registrada como 'running'.
        audit.service.service.submit(
            principal=PRINCIPAL,
            idempotency_key=occurrence_key(job["id"], NOW.isoformat()),
            **audit.selectors,
        )
    monkeypatch.setattr(audit.authority, "capture", capture)
    llm = Service()
    tick(audit, llm, NOW)
    status = security_status(store.get(job["id"]))
    assert status["summary"]["failure"] == "audit_interrupted"
    assert len(llm.envelopes) == 1


def _audit_create_argv(audit, *extra):
    return [
        "cron",
        "audit-create",
        "--name",
        "Auditoria",
        "--project",
        audit.selectors["project"],
        "--revision",
        audit.selectors["revision"],
        "--proposal",
        "diaria-leve",
        "--deliver",
        "telegram:operadora",
        "--json",
        *extra,
    ]


@pytest.fixture
def cli(audit, monkeypatch):
    monkeypatch.setenv("KAIROS_HOME", str(audit.home))
    monkeypatch.setenv("KAIROS_PROJECT_AUTHORITY_HOME", str(audit.authority.home))
    monkeypatch.delenv("KAIROS_AUDIT_GRANT", raising=False)
    return audit


def test_cli_cria_desativado_com_grant_por_stdin_e_mostra_estado(cli, monkeypatch, capsys):
    import io

    from kairos_cli.main import main

    monkeypatch.setattr("sys.stdin", io.StringIO(cli.selectors["grant"] + "\n"))
    assert main(_audit_create_argv(cli, "--grant-stdin")) == 0
    created = json.loads(capsys.readouterr().out)
    assert created["paused"] and created["monitor"]["type"] == "security_audit"
    assert main(["cron", "audit-status", created["id"], "--json"]) == 0
    status = json.loads(capsys.readouterr().out)
    assert status["enabled"] is False and status["summary"] is None
    assert main(["cron", "resume", created["id"]]) == 1
    assert JobStore(cli.home).get(created["id"])["paused"]
    monkeypatch.setattr("sys.stdin", io.StringIO(cli.selectors["grant"]))
    assert main(["cron", "audit-activate", created["id"], "--grant-stdin"]) == 0
    assert not JobStore(cli.home).get(created["id"])["paused"]


def test_cli_recusa_grant_na_linha_de_comando(cli, capsys):
    from kairos_cli.main import main

    assert main(_audit_create_argv(cli, "--grant", cli.selectors["grant"])) == 1
    assert "linha de comando" in capsys.readouterr().err
    assert JobStore(cli.home).list() == []


def test_cli_le_grant_de_arquivo_privado_e_recusa_arquivo_aberto(cli, tmp_path, capsys):
    from kairos_cli.main import main

    secret = tmp_path / "grant"
    secret.write_text(cli.selectors["grant"] + "\n")
    secret.chmod(0o644)
    assert main(_audit_create_argv(cli, "--grant-file", str(secret))) == 1
    assert "0600" in capsys.readouterr().err
    link = tmp_path / "grant-link"
    link.symlink_to(secret)
    secret.chmod(0o600)
    assert main(_audit_create_argv(cli, "--grant-file", str(link))) == 1
    capsys.readouterr()
    assert JobStore(cli.home).list() == []
    assert main(_audit_create_argv(cli, "--grant-file", str(secret))) == 0
    assert len(JobStore(cli.home).list()) == 1


def test_cli_le_grant_do_ambiente_e_recusa_duas_fontes(cli, monkeypatch, tmp_path, capsys):
    from kairos_cli.main import main

    monkeypatch.setenv("KAIROS_AUDIT_GRANT", cli.selectors["grant"])
    secret = tmp_path / "grant"
    secret.write_text(cli.selectors["grant"])
    secret.chmod(0o600)
    assert main(_audit_create_argv(cli, "--grant-file", str(secret))) == 1
    assert "uma fonte" in capsys.readouterr().err
    assert main(_audit_create_argv(cli)) == 0
    assert len(JobStore(cli.home).list()) == 1


def test_api_mostra_estado_e_recusa_retomar_sem_autorizacao(audit, app_state_patcher):
    from fastapi.testclient import TestClient

    from kairos_web.server import SESSION_TOKEN, TOKEN_HEADER, app

    store, job = create_job(audit)
    app_state_patcher.set(app.state, "kairos_home", audit.home)
    client = TestClient(app, headers={TOKEN_HEADER: SESSION_TOKEN})
    response = client.get(f"/api/cron/jobs/{job['id']}/audit")
    assert response.status_code == 200 and response.json()["enabled"] is False
    refused = client.patch(f"/api/cron/jobs/{job['id']}", json={"paused": False})
    assert refused.status_code == 422 and "autorização" in refused.json()["detail"]
    assert store.get(job["id"])["paused"]
    run = client.post(f"/api/cron/jobs/{job['id']}/monitor/run")
    assert run.status_code == 422


def test_job_guarda_so_principal_projeto_e_revisao(audit):
    """O grant é resolvido no tick; o job não guarda credencial."""
    store, job = create_job(audit)
    assert set(job["monitor"]) == {"type", "principal", "project", "revision", "profile"}
    assert audit.selectors["grant"] not in store.path.read_text()


# -- montagem real do AuditService (sem backend injetado) -------------------


@pytest.fixture
def installed(tmp_path, monkeypatch):
    """Instalação como a documentada no E1.5: autoridade, `state.db` do
    KAIROS_HOME e âncora privada fora dos backups, provisionada offline."""
    from kairos_security.service import AuditService

    authority, selectors, _ = register(tmp_path, {"app.py": b"print('ok')\n"})
    home = tmp_path / "kairos"
    home.mkdir()
    state = home / "state.db"
    with closing(connect(state)) as db:
        initialize_schema(db)
    anchor = tmp_path / "admin"
    anchor.mkdir(mode=0o700)
    AuditService(authority, state, anchor=anchor).provision()
    monkeypatch.setenv("KAIROS_HOME", str(home))
    monkeypatch.setenv("KAIROS_PROJECT_AUTHORITY_HOME", str(authority.home))
    monkeypatch.setenv("KAIROS_AUDIT_ANCHOR", str(anchor))
    store = JobStore(home)
    job = create_security_audit_job(
        store,
        authority,
        principal=PRINCIPAL,
        name="Auditoria",
        delivery={"target": "telegram:operadora"},
        schedule={"kind": "interval", "minutes": 60},
        **selectors,
    )
    activate_security_audit_job(store, authority, job["id"], grant=selectors["grant"])
    return SimpleNamespace(home=home, store=store, job=job, anchor=anchor)


def test_tick_do_scheduler_usa_o_audit_service_configurado(installed):
    due = datetime.now(UTC) - timedelta(minutes=1)
    make_due(installed.store, installed.job["id"], due)
    llm = Service()
    asyncio.run(Scheduler(installed.home, llm).tick())
    status = security_status(installed.store.get(installed.job["id"]))
    assert status["last_run_id"] is not None and status["last_outcome"] == "no_change"
    assert status["summary"]["failure"] is None
    assert status["summary"]["policy_outcome"] == "pass"
    assert llm.envelopes == []


def test_kairos_cron_tick_da_cli_coleta_pela_montagem_real(installed, capsys):
    from kairos_cli.main import main

    make_due(installed.store, installed.job["id"], datetime.now(UTC) - timedelta(minutes=1))
    assert main(["cron", "tick", "--json"]) == 0
    capsys.readouterr()
    status = security_status(installed.store.get(installed.job["id"]))
    assert status["last_run_id"] is not None
    assert status["summary"]["execution_state"] == "completed"


def test_ancora_ausente_ou_relativa_e_falha_visivel(installed, monkeypatch):
    for value in (None, "admin-relativo"):
        if value is None:
            monkeypatch.delenv("KAIROS_AUDIT_ANCHOR")
        else:
            monkeypatch.setenv("KAIROS_AUDIT_ANCHOR", value)
        make_due(installed.store, installed.job["id"], datetime.now(UTC) - timedelta(minutes=1))
        asyncio.run(Scheduler(installed.home, Service()).tick())
        status = security_status(installed.store.get(installed.job["id"]))
        assert status["summary"]["failure"] == "audit_unavailable"


# -- comparação por achado com a identificação do AuditRun ------------------


def run_with(findings, *, refs=True, complete=True):
    """AuditRun terminal no formato do E1.5; ``refs=False`` = execução antiga."""
    counts = {s.value: 0 for s in Severity}
    for _ref, severity in findings:
        counts[severity] += 1
    result = {
        "profile_version": 1,
        "policy_version": 2,
        "threshold": "high",
        "coverage_complete": complete,
        "checks": [
            {
                "id": cid,
                "state": "completed" if complete else "failed",
                "error": None if complete else "read_error",
                "detector_version": scanner.DETECTOR_VERSIONS.get(cid),
            }
            for cid in CHECKS
        ],
        "counts": counts,
    }
    if refs:
        result["findings"] = [
            {"ref": ref * 32, "severity": severity, "check": "snapshot_sast", "rule": "SEC-SRC-001"}
            for ref, severity in findings
        ]
    return SimpleNamespace(
        profile="snapshot_static",
        execution_state="completed" if complete else "partial",
        policy_outcome="pass",
        error_code=None,
        result=result,
    )


def test_troca_de_achado_na_mesma_severidade_alerta():
    base = evaluate_audit_change(None, run_with([("a", "medium")])).summary
    assert base.granularity == "fingerprint"
    swapped = evaluate_audit_change(base, run_with([("b", "medium")]))
    assert swapped.alert and "new_finding" in swapped.reasons
    assert swapped.new == {"medium": 1} and swapped.resolved == {"medium": 1}


def test_agravamento_e_reincidencia_por_identificacao_do_audit_run():
    base = evaluate_audit_change(None, run_with([("a", "low")])).summary
    worse = evaluate_audit_change(base, run_with([("a", "high")]))
    assert worse.alert and worse.aggravated == {"high": 1} and worse.new == {}
    gone = evaluate_audit_change(worse.summary, run_with([]))
    back = evaluate_audit_change(gone.summary, run_with([("a", "high")]))
    assert back.recurring == {"high": 1}


def test_execucao_antiga_sem_identificacao_compara_por_contagem_e_depois_migra():
    old = evaluate_audit_change(None, run_with([("a", "medium")], refs=False)).summary
    assert old.granularity == "counts"
    # Mesmo estado, agora identificado: sem alerta, e a comparação passa a ser
    # por achado (a troca seguinte na mesma severidade é vista).
    migrated = evaluate_audit_change(old, run_with([("a", "medium")]))
    assert not migrated.alert and migrated.summary.granularity == "fingerprint"
    swapped = evaluate_audit_change(migrated.summary, run_with([("b", "medium")]))
    assert swapped.alert and "new_finding" in swapped.reasons


def test_migracao_com_cobertura_parcial_nao_perde_achado_carregado():
    old = evaluate_audit_change(None, run_with([("a", "high")], refs=False)).summary
    partial = evaluate_audit_change(old, run_with([], complete=False))
    assert partial.summary.counts == (("high", 1),) and partial.resolved == {}
    assert partial.summary.granularity == "counts"


def test_identificacao_ausente_por_teto_cai_para_contagem():
    capped = run_with([("a", "medium")])
    capped.result["findings"] = None
    assert evaluate_audit_change(None, capped).summary.granularity == "counts"


def test_tick_real_alerta_troca_de_achado_na_mesma_severidade(audit, monkeypatch):
    store, job = create_job(audit)
    activate_security_audit_job(store, audit.authority, job["id"], grant=audit.selectors["grant"])
    inspect = scanner.audit_snapshot

    def with_(ident):
        def scan(snapshot):
            found = inspect(snapshot)
            found.findings.append(finding(ident, Severity.MEDIUM))
            return found

        return scan

    monkeypatch.setattr(scanner, "audit_snapshot", with_("A"))
    make_due(store, job["id"], NOW)
    llm = Service()
    tick(audit, llm, NOW)
    assert len(llm.envelopes) == 1  # linha de base com achado
    monkeypatch.setattr(scanner, "audit_snapshot", with_("B"))
    later = NOW + timedelta(hours=1)
    make_due(store, job["id"], later)
    tick(audit, llm, later)
    assert len(llm.envelopes) == 2 and "new_finding" in llm.envelopes[1].content
    summary = security_status(store.get(job["id"]))["summary"]
    assert summary["granularity"] == "fingerprint"
