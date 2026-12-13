"""3ª rodada do PR #183: cadastro preso à montagem, episódio novo na ativação,
destino de entrega obrigatório e mutações sobreviventes da ponte."""

import asyncio
import time
from datetime import timedelta
from threading import Event

import pytest
import test_cron_audit_broker as base
from test_audit_service import PRINCIPAL
from test_cron_audit_broker import _due, _serve
from test_cron_audit_broker_review import _key, _params, _slow
from test_cron_security_monitor import Service, make_due

from kairos_cron.audit_bridge import AuditBridge
from kairos_cron.scheduler import Scheduler
from kairos_cron.security_monitor import activate_security_audit_job, security_status
from kairos_runtime.client import RuntimeClient

#: Fixture da suíte da ponte (autoridade, `AuditService` e SQLite reais).
broker = base.broker


def _tick(broker, now, llm, *, bridge=None):
    async def run():
        served = bridge or AuditBridge.configured(broker.home, grace=30)
        _host, server = await _serve(broker.home, served)
        try:
            await Scheduler(broker.home, llm, audit_process="web").tick(now=now)
        finally:
            server.close()
            await server.wait_closed()

    asyncio.run(run())
    return security_status(broker.store.get(broker.job["id"]))


def _move_registration(broker):
    """Simula o broker recriado ou o host reiniciado: o cadastro gravado pertence
    a outra identidade de montagem (boot, namespace, montagem)."""
    with broker.authority.connection(write=True) as db:
        db.execute(
            "UPDATE projects SET catalog_identity='outro-boot:1:2:3:4' WHERE id=?",
            (broker.selectors["project"],),
        )


def _new_grant(broker):
    return broker.authority.grant(
        PRINCIPAL,
        broker.selectors["project"],
        broker.selectors["revision"],
        expires=int(time.time()) + 120,
    )


# -- 1. cadastro de outra montagem e episódio novo na ativação --------------


def test_cadastro_de_outra_montagem_tem_codigo_proprio_e_sem_vazamento(broker):
    _move_registration(broker)
    llm = Service()
    bridge = AuditBridge.configured(broker.home, grace=30)
    status = _tick(broker, _due(broker), llm, bridge=bridge)
    assert status["summary"]["failure"] == "audit_project_registration_stale"
    assert bridge.served == 0 and not bridge._tasks  # recusado na admissão do broker
    assert len(llm.envelopes) == 1
    content = llm.envelopes[0].content
    assert "audit_project_registration_stale" in content
    assert "outro-boot" not in content and str(broker.home) not in content


def test_cadastro_de_outra_montagem_no_processo_unico(broker):
    """O `kairos cron tick` de processo único distingue o mesmo caso."""
    from kairos_cron.security_monitor import configured_audit_backend

    _move_registration(broker)
    backend = configured_audit_backend(broker.home, process="single")
    asyncio.run(Scheduler(broker.home, Service(), audit_backend=backend).tick(now=_due(broker)))
    status = security_status(broker.store.get(broker.job["id"]))
    assert status["summary"]["failure"] == "audit_project_registration_stale"


def test_reativacao_comeca_episodio_novo_e_o_alerta_reaparece(broker):
    llm = Service()
    start = _due(broker)
    assert _tick(broker, start, llm)["summary"]["failure"] is None
    _move_registration(broker)
    for hour in (1, 2):
        moment = start + timedelta(hours=hour)
        make_due(broker.store, broker.job["id"], moment)
        _tick(broker, moment, llm)
    assert len(llm.envelopes) == 1  # a mesma falha repetida não realerta
    # Reativação inócua (grant novo, cadastro ainda de outra montagem).
    activate_security_audit_job(
        broker.store, broker.authority, broker.job["id"], grant=_new_grant(broker)
    )
    later = start + timedelta(hours=3)
    make_due(broker.store, broker.job["id"], later)
    status = _tick(broker, later, llm)
    assert status["summary"]["failure"] == "audit_project_registration_stale"
    assert len(llm.envelopes) == 2  # a ativação abriu um episódio novo


def test_receita_documentada_religa_o_monitor_depois_de_recriar_o_broker(broker):
    """A receita de docs/agendamentos.md: retirar, recadastrar, monitor novo."""
    from kairos_cron.security_monitor import (
        activate_security_audit_job,
        create_security_audit_job,
    )
    from kairos_tools.authorization import WEB_PROJECT_OPERATOR, AuthorityDenied

    llm = Service()
    _move_registration(broker)
    assert _tick(broker, _due(broker), llm)["summary"]["failure"] == (
        "audit_project_registration_stale"
    )
    # Recadastrar a mesma revisão sem retirar é recusado (identidade divergente).
    catalog, revision = broker.home.parent / "catalog", broker.selectors["revision"]
    with pytest.raises(AuthorityDenied):
        broker.authority.register(catalog, revision)
    # A receita.
    broker.store.remove(broker.job["id"])
    broker.authority.retire(broker.selectors["project"])
    project = broker.authority.register(catalog, revision)
    grant = broker.authority.grant(
        WEB_PROJECT_OPERATOR, project, revision, expires=int(time.time()) + 120
    )
    job = create_security_audit_job(
        broker.store,
        broker.authority,
        principal=WEB_PROJECT_OPERATOR,
        project=project,
        revision=revision,
        grant=grant,
        name="Auditoria diária",
        schedule={"kind": "interval", "minutes": 60},
        delivery={"target": "telegram:operadora"},
    )
    activate_security_audit_job(broker.store, broker.authority, job["id"], grant=grant)
    assert project != broker.selectors["project"]
    make_due(broker.store, job["id"], _due(broker))
    asyncio.run(_serve_and_tick(broker))
    status = security_status(broker.store.get(job["id"]))
    assert status["summary"]["failure"] is None
    assert status["summary"]["execution_state"] == "completed"


async def _serve_and_tick(broker):
    from datetime import UTC, datetime

    bridge = AuditBridge.configured(broker.home, grace=30)
    _host, server = await _serve(broker.home, bridge)
    try:
        await Scheduler(broker.home, Service(), audit_process="web").tick(now=datetime.now(UTC))
    finally:
        server.close()
        await server.wait_closed()


# -- 2. destino de entrega obrigatório ------------------------------------


def test_monitor_de_auditoria_exige_destino_de_entrega(broker):
    from kairos_cron.security_monitor import create_security_audit_job

    for delivery in (None, {}):
        with pytest.raises(ValueError, match="destino de entrega"):
            create_security_audit_job(
                broker.store,
                broker.authority,
                principal=PRINCIPAL,
                name="Sem destino",
                proposal="diaria-leve",
                delivery=delivery,
                **broker.selectors,
            )
    assert [job["id"] for job in broker.store.list()] == [broker.job["id"]]
    assert broker.store.get(broker.job["id"])["delivery"]["target"]


def test_cli_audit_create_exige_deliver(broker, monkeypatch, capsys):
    import io

    from kairos_cli.main import main

    argv = [
        "cron",
        "audit-create",
        "--name",
        "Auditoria",
        "--project",
        broker.selectors["project"],
        "--revision",
        broker.selectors["revision"],
        "--proposal",
        "diaria-leve",
        "--grant-stdin",
    ]
    monkeypatch.setattr("sys.stdin", io.StringIO(broker.selectors["grant"]))
    with pytest.raises(SystemExit):
        main(argv)  # argparse: --deliver obrigatório
    capsys.readouterr()
    monkeypatch.setattr("sys.stdin", io.StringIO(broker.selectors["grant"]))
    assert main([*argv, "--deliver", "telegram:operadora", "--json"]) == 0
    jobs = [job for job in broker.store.list() if job["id"] != broker.job["id"]]
    assert [job["delivery"] for job in jobs] == [{"target": "telegram:operadora"}]


# -- 3. mutações sobreviventes da ponte -----------------------------------


def test_chave_conhecida_resolve_o_grant_de_novo(broker):
    entered, release = Event(), Event()

    async def run():
        bridge = AuditBridge.configured(broker.home, grace=0.2)
        bridge.backend.service._run_snapshot = _slow(entered, release)
        _host, server = await _serve(broker.home, bridge)
        client = RuntimeClient(broker.home / "run" / "runtime.sock")
        key = _key(11)
        try:
            assert (await client.audit_collect(**_params(broker, key)))["outcome"] == "pending"
            release.set()
            await asyncio.wait_for(asyncio.shield(bridge._tasks[key]), 30)
            broker.authority.revoke(broker.selectors["grant"])  # grant some
            return await client.audit_collect(**_params(broker, key))
        finally:
            release.set()
            await client.aclose()
            server.close()
            await server.wait_closed()

    answer = asyncio.run(run())
    assert answer == {"outcome": "failure", "code": "authority_denied", "run_id": None}


def test_pedido_guardado_e_esquecido_depois_do_desfecho(broker):
    async def run():
        bridge = AuditBridge.configured(broker.home, grace=30)
        key = _key(12)
        assert await bridge.admit(_params(broker, key)) is None
        answer = await bridge.outcome(key)
        return answer, dict(bridge._admitted), dict(bridge._tasks)

    answer, admitted, tasks = asyncio.run(run())
    assert answer["outcome"] == "run"
    assert admitted == {} and tasks == {}


def test_reserva_do_teto_volta_quando_a_admissao_e_recusada(broker):
    async def run():
        bridge = AuditBridge.configured(broker.home, grace=30)
        bridge.max_inflight = 1
        refused = await bridge.admit(_params(broker, _key(13), activation_digest="f" * 64))
        admitted = await bridge.admit(_params(broker, _key(14)))
        await asyncio.gather(*bridge._tasks.values(), return_exceptions=True)
        return refused, admitted

    refused, admitted = asyncio.run(run())
    assert refused["outcome"] == "failure"
    assert admitted is None  # a vaga do teto voltou: a admissão seguinte entra
