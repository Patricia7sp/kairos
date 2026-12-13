"""Revisão do PR #183 (E1.7-impl): espera pelo broker, admissão conferida,
`run` conferido no cliente, teto concorrente, âncora e desligamento."""

import asyncio
import logging
import os
from datetime import timedelta
from threading import Event, Thread

import pytest
import test_cron_audit_broker as base
from test_audit_service import PRINCIPAL, inline_snapshot
from test_cron_audit_broker import _due, _serve
from test_cron_security_monitor import NOW, Service, make_due

from kairos_cron.audit_bridge import AuditBridge, decode_outcome
from kairos_cron.scheduler import Scheduler
from kairos_cron.security_monitor import occurrence_key, security_status
from kairos_runtime.client import RuntimeClient
from kairos_runtime.errors import RuntimeErrorInfo

#: Fixture da suíte da ponte (autoridade, `AuditService` e SQLite reais).
broker = base.broker


def _digest(broker):
    return broker.store.get(broker.job["id"])["monitor_state"]["activation"]["grant_digest"]


def _params(broker, key, **overrides):
    return {
        "principal": PRINCIPAL,
        "project": broker.selectors["project"],
        "revision": broker.selectors["revision"],
        "activation_digest": _digest(broker),
        "idempotency_key": key,
        **overrides,
    }


def _key(i):
    return f"{i:08x}-0000-4000-8000-{i:012x}"


class _HeldAuthority:
    """Segura a trava da autoridade numa thread até ``release``."""

    def __init__(self, authority):
        self.authority, self.held, self.release = authority, Event(), Event()
        self.thread = Thread(target=self._hold, daemon=True)

    def _hold(self):
        with self.authority.connection(write=True):
            self.held.set()
            self.release.wait(30)

    def __enter__(self):
        self.thread.start()
        assert self.held.wait(10)
        return self

    def __exit__(self, *exc):
        self.release.set()
        self.thread.join(10)


def _slow(entered, release, calls=None):
    def snapshot(*args, **kwargs):
        if calls is not None:
            calls.append(None)
        entered.set()
        assert release.wait(30)
        return inline_snapshot(*args, **kwargs)

    return snapshot


# -- 1. códigos de espera da admissão são espera, com teto ------------------


def test_trava_da_autoridade_ocupada_e_espera_e_depois_stalled(broker):
    async def run():
        bridge = AuditBridge.configured(broker.home, grace=5)
        bridge.authority_timeout = 0.2
        _host, server = await _serve(broker.home, bridge)
        llm = Service()
        outcomes = []
        try:
            start = _due(broker)
            with _HeldAuthority(broker.authority):
                for hour in range(4):
                    moment = start + timedelta(hours=hour)
                    make_due(broker.store, broker.job["id"], moment)
                    async with asyncio.timeout(15):
                        await Scheduler(broker.home, llm, audit_process="web").tick(now=moment)
                    status = security_status(broker.store.get(broker.job["id"]))
                    outcomes.append((status["last_outcome"], len(llm.envelopes)))
            return outcomes, status
        finally:
            server.close()
            await server.wait_closed()

    outcomes, status = asyncio.run(run())
    assert outcomes[:3] == [("pending", 0)] * 3
    assert outcomes[3] == ("collection_failed", 1)
    assert status["summary"]["failure"] == "audit_collection_stalled"


def test_teto_de_coletas_no_broker_e_espera_e_depois_stalled(broker):
    entered, release = Event(), Event()

    async def run():
        bridge = AuditBridge.configured(broker.home, grace=0.2)
        bridge.max_inflight = 1
        bridge.backend.service._run_snapshot = _slow(entered, release)
        _host, server = await _serve(broker.home, bridge)
        llm = Service()
        outcomes = []
        try:
            assert await bridge.admit(_params(broker, _key(1))) is None
            assert await asyncio.to_thread(entered.wait, 10)
            start = _due(broker)
            for hour in range(4):
                moment = start + timedelta(hours=hour)
                make_due(broker.store, broker.job["id"], moment)
                await Scheduler(broker.home, llm, audit_process="web").tick(now=moment)
                status = security_status(broker.store.get(broker.job["id"]))
                outcomes.append((status["last_outcome"], len(llm.envelopes)))
            return outcomes
        finally:
            release.set()
            server.close()
            await server.wait_closed()

    outcomes = asyncio.run(run())
    assert outcomes[:3] == [("pending", 0)] * 3
    assert outcomes[3] == ("collection_failed", 1)


# -- 2. chave conhecida não pula a conferência ------------------------------


def test_chave_conhecida_confere_principal_projeto_e_digest(broker):
    entered, release = Event(), Event()

    async def run():
        bridge = AuditBridge.configured(broker.home, grace=0.2)
        bridge.backend.service._run_snapshot = _slow(entered, release)
        _host, server = await _serve(broker.home, bridge)
        client = RuntimeClient(broker.home / "run" / "runtime.sock")
        key = _key(7)
        try:
            assert (await client.audit_collect(**_params(broker, key)))["outcome"] == "pending"
            release.set()
            task = bridge._tasks[key]
            await asyncio.wait_for(asyncio.shield(task), 30)
            intruders = []
            for override in (
                {"principal": "intruso"},
                {"activation_digest": "f" * 64},
                {"revision": "b" * 40},
            ):
                intruders.append(await client.audit_collect(**_params(broker, key, **override)))
            legit = await client.audit_collect(**_params(broker, key))
            return intruders, legit
        finally:
            release.set()
            await client.aclose()
            server.close()
            await server.wait_closed()

    intruders, legit = asyncio.run(run())
    assert all(answer["outcome"] == "failure" for answer in intruders)
    assert legit["outcome"] == "run"


def test_chave_alheia_com_grant_valido_de_outro_projeto_e_recusada(broker, tmp_path):
    """Quem tem acesso legítimo a outro projeto não lê a coleta de uma chave alheia."""
    import time

    from test_security_snapshot import export

    from kairos_cron.security_monitor import activation_record

    other = tmp_path / "outro"
    other.mkdir()
    published = export(other, {"b.py": b"print('b')\n"})
    project = broker.authority.register(other / "catalog", published["revision"])
    grant = broker.authority.grant(
        PRINCIPAL, project, published["revision"], expires=int(time.time()) + 120
    )
    foreign = {
        "project": project,
        "revision": published["revision"],
        "activation_digest": activation_record(grant, NOW)["grant_digest"],
    }

    async def run():
        bridge = AuditBridge.configured(broker.home, grace=30)
        _host, server = await _serve(broker.home, bridge)
        client = RuntimeClient(broker.home / "run" / "runtime.sock")
        key = _key(9)
        entered, release = Event(), Event()
        bridge.backend.service._run_snapshot = _slow(entered, release)
        try:
            bridge.grace = 0.2
            assert (await client.audit_collect(**_params(broker, key)))["outcome"] == "pending"
            release.set()
            await asyncio.wait_for(asyncio.shield(bridge._tasks[key]), 30)
            stolen = await client.audit_collect(**_params(broker, key, **foreign))
            legit = await client.audit_collect(**_params(broker, key))
            return stolen, legit
        finally:
            release.set()
            await client.aclose()
            server.close()
            await server.wait_closed()

    stolen, legit = asyncio.run(run())
    assert stolen["outcome"] == "failure" and "run" not in stolen
    assert legit["outcome"] == "run"


# -- 3. o cliente confere o `run` ------------------------------------------


def _run_payload(**overrides):
    run = {
        "id": "run_" + "a" * 64,
        "project": "projeto",
        "revision": "revisao",
        "profile": "snapshot_static",
        "started_at": 1.0,
        "ended_at": 2.0,
        "execution_state": "completed",
        "policy_outcome": "pass",
        "result": None,
        "error_code": None,
        "cancel_requested_at": None,
    }
    return {"outcome": "run", "run": {**run, **overrides}}


def test_cliente_recusa_run_de_outro_projeto_revisao_ou_perfil():
    expected = {"project": "projeto", "revision": "revisao"}
    _run_id, observed = decode_outcome(_run_payload(), expected=expected)
    assert observed.project == "projeto"
    for override in (
        {"project": "outro"},
        {"revision": "outra"},
        {"profile": "local_runtime"},
    ):
        _run_id, failure = decode_outcome(_run_payload(**override), expected=expected)
        assert failure.code == "invalid_result"


def test_cliente_recusa_run_em_execucao():
    expected = {"project": "projeto", "revision": "revisao"}
    _run_id, failure = decode_outcome(_run_payload(execution_state="running"), expected=expected)
    assert failure.code == "audit_unavailable"


# -- 4. teto de coletas sob concorrência -----------------------------------


def test_teto_de_coletas_resiste_a_admissoes_simultaneas(broker):
    entered, release = Event(), Event()

    async def run():
        bridge = AuditBridge.configured(broker.home, grace=0.2)
        bridge.backend.service._run_snapshot = _slow(entered, release)
        try:
            answers = await asyncio.gather(
                *(bridge.admit(_params(broker, _key(i))) for i in range(12))
            )
            running = sum(not task.done() for task in bridge._tasks.values())
            return answers, len(bridge._tasks), running
        finally:
            release.set()
            await asyncio.gather(*bridge._tasks.values(), return_exceptions=True)

    answers, created, _running = asyncio.run(run())
    assert created == 8
    assert sum(answer == {"outcome": "pending"} for answer in answers) == 4


# -- 5. âncora configurada e ausente é recusada na partida ------------------


@pytest.mark.parametrize("problem", ["ausente", "sem-escrita"])
def test_ancora_configurada_e_inutilizavel_desliga_a_ponte_com_log(
    broker, monkeypatch, tmp_path, caplog, problem
):
    anchor = tmp_path / "ancora-quebrada"
    if problem == "sem-escrita":
        anchor.mkdir(mode=0o500)
    monkeypatch.setenv("KAIROS_AUDIT_ANCHOR", str(anchor))
    caplog.set_level(logging.ERROR)
    try:
        assert AuditBridge.configured(broker.home) is None
    finally:
        if anchor.exists():
            os.chmod(anchor, 0o700)
    assert "âncora de auditoria" in caplog.text
    assert str(anchor) not in caplog.text


# -- 7. mutações sobreviventes ----------------------------------------------


def test_admissao_compartilha_a_cerca_com_operacoes_de_sessao(broker):
    async def run():
        bridge = AuditBridge.configured(broker.home, grace=30)
        host, server = await _serve(broker.home, bridge)
        held, release = asyncio.Event(), asyncio.Event()

        async def session_operation():
            async with host.mutations.shared():
                held.set()
                await release.wait()

        owner = asyncio.create_task(session_operation())
        try:
            await held.wait()
            async with asyncio.timeout(20):
                await Scheduler(broker.home, Service(), audit_process="web").tick(now=_due(broker))
            return bridge.served
        finally:
            release.set()
            await owner
            server.close()
            await server.wait_closed()

    assert asyncio.run(run()) == 1


def test_pedido_com_campo_extra_e_recusado(broker):
    async def run():
        bridge = AuditBridge.configured(broker.home, grace=5)
        _host, server = await _serve(broker.home, bridge)
        client = RuntimeClient(broker.home / "run" / "runtime.sock")
        try:
            with pytest.raises(RuntimeErrorInfo):
                await client._call(
                    "audit.collect", {**_params(broker, _key(3)), "grant": "gr_" + "0" * 64}
                )
            return len(bridge._tasks)
        finally:
            await client.aclose()
            server.close()
            await server.wait_closed()

    assert asyncio.run(run()) == 0


def test_broker_sem_ponte_e_indisponivel_e_nao_espera(broker):
    async def run():
        _host, server = await _serve(broker.home, None)
        try:
            await Scheduler(broker.home, Service(), audit_process="web").tick(now=_due(broker))
        finally:
            server.close()
            await server.wait_closed()

    asyncio.run(run())
    status = security_status(broker.store.get(broker.job["id"]))
    assert status["last_outcome"] == "collection_failed"
    assert status["summary"]["failure"] == "audit_unavailable"


# -- 8. broker morto no meio da coleta não prende a vaga --------------------


def _die_during_collection(broker, monkeypatch, key):
    """Simula o broker morto (SIGKILL) com a coleta registrada e a vaga tomada."""
    from kairos_security.service import AuditService

    class Dies(BaseException):
        pass

    def die(*_args, **_kwargs):
        raise Dies()

    service = AuditService(broker.authority, broker.home / "state.db", anchor=base_anchor(broker))
    service._run_snapshot = inline_snapshot  # a morte acontece neste processo
    capture = broker.authority.capture
    monkeypatch.setattr(broker.authority, "capture", die)
    with pytest.raises(Dies):
        service.submit(principal=PRINCIPAL, idempotency_key=key, **broker.selectors)
    monkeypatch.setattr(broker.authority, "capture", capture)


def _tick_with_new_broker(broker, now):
    async def run():
        bridge = AuditBridge.configured(broker.home, grace=30)
        _host, server = await _serve(broker.home, bridge)
        try:
            await Scheduler(broker.home, Service(), audit_process="web").tick(now=now)
        finally:
            server.close()
            await server.wait_closed()

    asyncio.run(run())
    return security_status(broker.store.get(broker.job["id"]))


def test_coleta_morta_de_outra_chave_nao_prende_a_vaga_no_reinicio(broker, monkeypatch):
    _die_during_collection(
        broker, monkeypatch, occurrence_key("outro-job", "2026-01-01T00:00:00+00:00")
    )
    # A admissão nova toma a trava exclusiva do coletor: reconcilia a morta
    # como `interrupted` e libera a vaga na mesma transação.
    status = _tick_with_new_broker(broker, _due(broker))
    assert status["last_outcome"] == "no_change"
    assert status["summary"]["execution_state"] == "completed"


def test_coleta_morta_da_mesma_ocorrencia_vira_interrompida_e_a_seguinte_coleta(
    broker, monkeypatch
):
    now = _due(broker)
    due = broker.store.get(broker.job["id"])["next_run_at"]
    _die_during_collection(broker, monkeypatch, occurrence_key(broker.job["id"], due))
    status = _tick_with_new_broker(broker, now)
    assert status["summary"]["failure"] == "audit_interrupted"
    later = now + timedelta(hours=1)
    make_due(broker.store, broker.job["id"], later)
    status = _tick_with_new_broker(broker, later)
    assert status["summary"]["failure"] is None
    assert status["summary"]["execution_state"] == "completed"


def base_anchor(broker):
    return broker.home.parent / "admin"
