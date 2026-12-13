"""E1.7-impl: o tick do processo Web coleta auditorias pelo broker de runtime.

Pilha real: socket Unix, `_Host` do broker, `AuditService` com autoridade e
SQLite reais (coletor em processo filho) e o `Scheduler` declarado "web".
"""

import asyncio
import json
import logging
from contextlib import closing
from datetime import UTC, datetime, timedelta
from pathlib import Path
from threading import Event
from types import SimpleNamespace

import pytest
from test_audit_service import PRINCIPAL, inline_snapshot
from test_cron_security_monitor import Service, make_due
from test_security_snapshot import register

from kairos_cron.audit_bridge import AuditBridge
from kairos_cron.jobs import JobStore
from kairos_cron.scheduler import Scheduler
from kairos_cron.security_monitor import (
    activate_security_audit_job,
    create_security_audit_job,
    security_status,
)
from kairos_runtime import wire
from kairos_runtime.host import _Host
from kairos_security.events import load_security_events
from kairos_security.service import AuditService
from kairos_state import connect, initialize_schema


@pytest.fixture
def broker(tmp_path, monkeypatch):
    """Instalação do broker: autoridade, `state.db` do KAIROS_HOME e âncora."""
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
    (home / "run").mkdir(mode=0o700)
    return SimpleNamespace(
        home=home, store=store, job=job, authority=authority, selectors=selectors
    )


async def _serve(home: Path, bridge):
    host = _Host(config=None, audit=bridge)
    server = await asyncio.start_unix_server(host.handle, path=str(home / "run" / "runtime.sock"))
    return host, server


def _due(broker):
    now = datetime.now(UTC)
    make_due(broker.store, broker.job["id"], now - timedelta(minutes=1))
    return now


def test_tick_web_coleta_pelo_broker_e_grava_o_estado(broker):
    async def run():
        bridge = AuditBridge.configured(broker.home, grace=30)
        _host, server = await _serve(broker.home, bridge)
        try:
            now = _due(broker)
            llm = Service()
            await Scheduler(broker.home, llm, audit_process="web").tick(now=now)
            return llm, bridge
        finally:
            server.close()
            await server.wait_closed()

    llm, bridge = asyncio.run(run())
    status = security_status(broker.store.get(broker.job["id"]))
    assert status["last_run_id"] is not None and status["summary"]["failure"] is None
    assert status["summary"]["execution_state"] == "completed"
    assert status["last_outcome"] == "no_change" and llm.envelopes == []
    assert bridge.served == 1


def test_sem_broker_ou_sem_auditoria_no_broker_e_audit_unavailable(broker):
    now = _due(broker)
    asyncio.run(Scheduler(broker.home, Service(), audit_process="web").tick(now=now))
    status = security_status(broker.store.get(broker.job["id"]))
    assert status["summary"]["failure"] == "audit_unavailable"

    async def without_audit():
        _host, server = await _serve(broker.home, None)
        try:
            later = now + timedelta(hours=1)
            make_due(broker.store, broker.job["id"], later)
            await Scheduler(broker.home, Service(), audit_process="web").tick(now=later)
        finally:
            server.close()
            await server.wait_closed()

    asyncio.run(without_audit())
    assert security_status(broker.store.get(broker.job["id"]))["summary"]["failure"] == (
        "audit_unavailable"
    )


def test_vaga_ocupada_atravessa_o_socket_como_espera(broker):
    async def run():
        bridge = AuditBridge.configured(broker.home, grace=30)
        _host, server = await _serve(broker.home, bridge)
        try:
            now = _due(broker)
            with broker.authority.collector_lock(recover=True, descriptor=True) as lease:
                assert lease is not None
                await Scheduler(broker.home, Service(), audit_process="web").tick(now=now)
        finally:
            server.close()
            await server.wait_closed()

    asyncio.run(run())
    status = security_status(broker.store.get(broker.job["id"]))
    assert status["last_outcome"] == "pending" and status["summary"] is None


def test_cerca_do_broker_nao_fica_presa_durante_a_coleta(broker):
    entered, release = Event(), Event()

    def slow_snapshot(*args, **kwargs):
        entered.set()
        assert release.wait(20)
        return inline_snapshot(*args, **kwargs)

    async def run():
        bridge = AuditBridge.configured(broker.home, grace=0.2)
        bridge.backend.service._run_snapshot = slow_snapshot
        host, server = await _serve(broker.home, bridge)
        try:
            now = _due(broker)
            scheduler = Scheduler(broker.home, Service(), audit_process="web")
            await scheduler.tick(now=now)
            first = security_status(broker.store.get(broker.job["id"]))["last_outcome"]
            assert await asyncio.to_thread(entered.wait, 10)
            # Com a coleta em curso, a cerca exclusiva (recuperação, conta) entra.
            async with asyncio.timeout(2), host.mutations.exclusive():
                pass
            release.set()
            for _ in range(100):
                await scheduler.tick(now=now + timedelta(seconds=1))
                state = security_status(broker.store.get(broker.job["id"]))
                if state["last_outcome"] != "pending":
                    break
                await asyncio.sleep(0.1)
            return first, state
        finally:
            release.set()
            server.close()
            await server.wait_closed()

    first, state = asyncio.run(run())
    assert first == "pending"
    assert state["summary"]["execution_state"] == "completed"


def test_grant_nao_atravessa_o_socket_nem_vai_ao_log_ou_ao_diario(broker, monkeypatch, caplog):
    sent = []
    encode = wire.encode_message

    def record(message):
        sent.append(json.dumps(message))
        return encode(message)

    monkeypatch.setattr(wire, "encode_message", record)
    import kairos_runtime.client as client_module
    import kairos_runtime.host as host_module

    monkeypatch.setattr(client_module, "encode_message", record)
    monkeypatch.setattr(host_module, "encode_message", record)
    caplog.set_level(logging.DEBUG)

    async def run():
        bridge = AuditBridge.configured(broker.home, grace=30)
        _host, server = await _serve(broker.home, bridge)
        try:
            now = _due(broker)
            await Scheduler(broker.home, Service(), audit_process="web").tick(now=now)
        finally:
            server.close()
            await server.wait_closed()

    asyncio.run(run())
    grant = broker.selectors["grant"]
    secret = grant.removeprefix("gr_")
    traffic = "\n".join(sent)
    assert "audit.collect" in traffic
    journal = json.dumps(load_security_events(broker.home).events)
    for where in (traffic, caplog.text, journal, broker.store.path.read_text()):
        assert grant not in where and secret not in where and secret[:16] not in where


EXPECTED = {"project": "projeto", "revision": "revisao"}


def test_resposta_fora_do_contrato_e_indisponivel():
    from kairos_cron.audit_bridge import decode_outcome

    for value in (
        None,
        {"outcome": "failure", "code": "Código Livre", "run_id": None},
        {"outcome": "failure", "code": "x", "run_id": "nao-e-run"},
        {"outcome": "run", "run": {"id": "run_" + "0" * 64}},
        {"outcome": "pending", "extra": 1},
    ):
        assert decode_outcome(value, expected=EXPECTED)[1].code == "audit_unavailable"
    # Códigos de espera chegam como espera (``pending``), nunca como falha.
    for code in ("audit_capacity_unavailable", "audit_storage_busy"):
        assert decode_outcome(
            {"outcome": "failure", "code": code, "run_id": None}, expected=EXPECTED
        ) == (
            None,
            None,
        )
    run_id, failure = decode_outcome(
        {"outcome": "failure", "code": "audit_timeout", "run_id": None}, expected=EXPECTED
    )
    assert run_id is None and failure.code == "audit_timeout"


def test_pedido_invalido_no_socket_nao_coleta(broker):
    from kairos_runtime.client import RuntimeClient
    from kairos_runtime.errors import RuntimeErrorInfo

    async def run():
        bridge = AuditBridge.configured(broker.home, grace=5)
        _host, server = await _serve(broker.home, bridge)
        client = RuntimeClient(broker.home / "run" / "runtime.sock")
        try:
            with pytest.raises(RuntimeErrorInfo):
                await client._call("audit.collect", {"principal": PRINCIPAL})
            digest = broker.store.get(broker.job["id"])["monitor_state"]["activation"][
                "grant_digest"
            ]
            good_key = "0" * 8 + "-0000-4000-8000-" + "0" * 12
            for bad in ({"activation_digest": "não-é-digest"}, {"idempotency_key": "chave"}):
                with pytest.raises(RuntimeErrorInfo):
                    await client.audit_collect(
                        **{
                            "principal": PRINCIPAL,
                            "project": broker.selectors["project"],
                            "revision": broker.selectors["revision"],
                            "activation_digest": digest,
                            "idempotency_key": good_key,
                            **bad,
                        }
                    )
            return bridge.served + len(bridge._tasks)
        finally:
            await client.aclose()
            server.close()
            await server.wait_closed()

    assert asyncio.run(run()) == 0


def test_broker_recusa_grant_trocado_sem_coletar(broker):
    import time

    broker.authority.revoke(broker.selectors["grant"])
    broker.authority.grant(
        PRINCIPAL,
        broker.selectors["project"],
        broker.selectors["revision"],
        expires=int(time.time()) + 120,
    )

    async def run():
        bridge = AuditBridge.configured(broker.home, grace=30)
        _host, server = await _serve(broker.home, bridge)
        try:
            await Scheduler(broker.home, Service(), audit_process="web").tick(now=_due(broker))
            return bridge
        finally:
            server.close()
            await server.wait_closed()

    bridge = asyncio.run(run())
    # Recusado na admissão do broker, sem abrir tarefa de coleta.
    assert bridge.served == 0 and not bridge._tasks
    status = security_status(broker.store.get(broker.job["id"]))
    assert status["summary"]["failure"] == "audit_activation_stale"
    assert status["last_run_id"] is None


def test_reinicio_do_broker_retoma_a_mesma_admissao_sem_coletar_de_novo(broker):
    entered, release = Event(), Event()
    calls = []

    def slow_snapshot(*args, **kwargs):
        calls.append(None)
        entered.set()
        assert release.wait(20)
        return inline_snapshot(*args, **kwargs)

    async def run():
        first = AuditBridge.configured(broker.home, grace=0.2)
        first.backend.service._run_snapshot = slow_snapshot
        _host, server = await _serve(broker.home, first)
        now = _due(broker)
        scheduler = Scheduler(broker.home, Service(), audit_process="web")
        try:
            await scheduler.tick(now=now)
            assert await asyncio.to_thread(entered.wait, 10)
        finally:
            server.close()
            await server.wait_closed()
        # "Reinício": outro broker, sem a tarefa da coleta em curso na memória.
        second = AuditBridge.configured(broker.home, grace=0.2)
        second.backend.service._run_snapshot = slow_snapshot
        _host, server = await _serve(broker.home, second)
        try:
            await scheduler.tick(now=now + timedelta(seconds=1))
            pending = security_status(broker.store.get(broker.job["id"]))["last_outcome"]
            release.set()
            for _ in range(100):
                await asyncio.sleep(0.1)
                await scheduler.tick(now=now + timedelta(seconds=2))
                state = security_status(broker.store.get(broker.job["id"]))
                if state["last_outcome"] != "pending":
                    return pending, state
            return pending, state
        finally:
            release.set()
            server.close()
            await server.wait_closed()

    pending, state = asyncio.run(run())
    assert pending == "pending"
    assert state["summary"]["execution_state"] == "completed"
    assert len(calls) == 1  # a mesma chave não reiniciou a coleta


def test_admissao_respeita_a_cerca_exclusiva_do_broker(broker):
    """Recuperação ou conta com a cerca exclusiva: a admissão espera a vez."""

    async def run():
        bridge = AuditBridge.configured(broker.home, grace=30)
        host, server = await _serve(broker.home, bridge)
        held, release = asyncio.Event(), asyncio.Event()

        async def recovery():
            async with host.mutations.exclusive():
                held.set()
                await release.wait()

        owner = asyncio.create_task(recovery())
        try:
            await held.wait()
            now = _due(broker)
            tick = asyncio.create_task(
                Scheduler(broker.home, Service(), audit_process="web").tick(now=now)
            )
            await asyncio.sleep(0.3)
            admitted_while_held = bool(bridge._tasks)
            release.set()
            await asyncio.wait_for(tick, 30)
            return admitted_while_held, bridge.served
        finally:
            release.set()
            await owner
            server.close()
            await server.wait_closed()

    admitted_while_held, served = asyncio.run(run())
    assert not admitted_while_held and served == 1
