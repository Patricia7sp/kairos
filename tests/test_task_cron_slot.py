"""Vaga pesada da E4.3 com o monitor de auditorias do cron (E1.7, #172/#175).

Tick real do scheduler, ``AuditService`` real e a vaga ``task_heavy_slot``
tomada de verdade, por outra coleta ou por outro backend.
"""

import threading
from contextlib import closing
from datetime import timedelta
from uuid import uuid4

import pytest
import test_cron_security_monitor as base
from test_audit_service import PRINCIPAL
from test_cron_security_monitor import NOW, Service, make_due, tick
from test_cron_security_round2 import activated

from kairos_cron.security_monitor import STALLED, occurrence_key, security_status
from kairos_state import connect

audit = base.audit


def _state_db(audit):
    return audit.authority.home.parent / "live" / "state.db"


def _slot(audit):
    with closing(connect(_state_db(audit))) as db:
        return dict(db.execute("SELECT * FROM task_heavy_slot").fetchone())


def _runs(audit):
    with closing(connect(_state_db(audit))) as db:
        return {
            row["idempotency_key"]: row["execution_state"]
            for row in db.execute("SELECT idempotency_key,execution_state FROM audit_runs")
        }


def _ticks_until_stalled(audit, store, job, llm):
    """Ticks de hora em hora com a vaga ocupada: espera e, acima do teto, ``stalled``."""
    for hour in range(5):
        moment = NOW + timedelta(hours=hour)
        make_due(store, job["id"], moment)
        tick(audit, llm, moment)
        status = security_status(store.get(job["id"]))
        if hour <= 2:  # teto: max(2 intervalos de 60 min, 1 h) = 2 h
            assert status["last_outcome"] == "pending", status
            assert status["summary"] is None or status["summary"]["failure"] is None
            assert llm.envelopes == []
    assert status["summary"]["failure"] == STALLED
    assert len(llm.envelopes) == 1  # um alerta no episódio, não um por tick
    return status


def test_web_collection_holding_the_slot_makes_the_cron_wait_then_stall(audit, monkeypatch):
    store, job = activated(audit)
    service = audit.service.service
    capture = audit.authority.capture
    entered, release = threading.Event(), threading.Event()

    def held(*args, **kwargs):
        entered.set()
        assert release.wait(60)
        return capture(*args, **kwargs)

    monkeypatch.setattr(audit.authority, "capture", held)
    web_key = str(uuid4())
    worker = threading.Thread(
        target=service.submit,
        kwargs={"principal": PRINCIPAL, "idempotency_key": web_key, **audit.selectors},
    )
    worker.start()
    try:
        assert entered.wait(20)
        held_slot = _slot(audit)
        assert held_slot["source_kind"] == "audit_run"
        llm = Service()
        _ticks_until_stalled(audit, store, job, llm)
        # A vaga continua com a coleta Web: o cron não a tomou nem a liberou.
        assert _slot(audit) == held_slot
        assert set(_runs(audit)) == {web_key}
    finally:
        release.set()
        worker.join(60)
    monkeypatch.setattr(audit.authority, "capture", capture)
    assert _slot(audit)["source_id"] is None
    after = NOW + timedelta(hours=5)
    make_due(store, job["id"], after)
    tick(audit, Service(), after)
    status = security_status(store.get(job["id"]))
    assert status["pending_since"] is None and status["summary"]["failure"] is None
    assert _slot(audit)["source_id"] is None


def test_slot_held_by_another_backend_with_free_collector_lock_is_also_a_wait(audit):
    store, job = activated(audit)
    with closing(connect(_state_db(audit))) as db, db:
        db.execute(
            "UPDATE task_heavy_slot SET generation=generation+1,source_kind='runtime_turn',"
            "source_id='turno-pesado',holder='runtime:broker',acquired_at=1 WHERE slot=1"
        )
    with audit.authority.collector_lock(recover=True) as free:
        assert free is not None  # a trava do coletor está livre: quem recusa é a vaga
    _ticks_until_stalled(audit, store, job, Service())
    assert _runs(audit) == {}
    assert _slot(audit)["source_id"] == "turno-pesado"


def test_cron_collection_releases_the_slot_when_it_finishes(audit):
    store, job = activated(audit)
    make_due(store, job["id"], NOW)
    tick(audit, Service(), NOW)
    key = occurrence_key(job["id"], NOW.isoformat())
    assert _runs(audit)[key] in {"completed", "partial"}
    slot = _slot(audit)
    assert slot["source_id"] is None and slot["generation"] == 1


class _Dies(BaseException):
    """Morte do processo do cron no meio da coleta."""


def test_interrupted_cron_collection_is_reconciled_and_frees_the_slot(audit, monkeypatch):
    store, job = activated(audit)
    service = audit.service.service

    def die(*_args, **_kwargs):
        raise _Dies()

    key = occurrence_key(job["id"], NOW.isoformat())
    with monkeypatch.context() as dying:
        dying.setattr(service, "_run_snapshot", die)
        with pytest.raises(_Dies):
            service.submit(principal=PRINCIPAL, idempotency_key=key, **audit.selectors)
    held = _slot(audit)
    assert held["source_kind"] == "audit_run" and _runs(audit)[key] == "running"
    make_due(store, job["id"], NOW)
    tick(audit, Service(), NOW + timedelta(minutes=5))
    assert _runs(audit)[key] == "interrupted"
    assert _slot(audit)["source_id"] is None
    status = security_status(store.get(job["id"]))
    assert status["last_outcome"] != "pending"
    assert audit.service.submits.count(key) == 1  # sem nova coleta da ocorrência
