"""Um job que só falha precisa dizer por quê e parar sozinho."""

import asyncio
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace

import pytest

from kairos_cron.jobs import (
    PERMANENT_FAILURE_LIMIT,
    TRANSIENT_FAILURE_LIMIT,
    TRANSIENT_FAILURE_WINDOW,
    JobStore,
)
from kairos_cron.scheduler import Scheduler
from kairos_observability.service_events import read_service_events

NOW = datetime(2026, 9, 12, 12, tzinfo=UTC)
REASON = "O modelo openrouter/retirado não está disponível no catálogo."


class Service:
    def __init__(self, *, fails=True, retryable=False, raises=False):
        self.fails, self.retryable, self.raises = fails, retryable, raises
        self.turns = 0

    async def stream(self, _envelope):
        self.turns += 1
        if self.raises:
            raise RuntimeError("segredo-interno")
        if self.fails:
            yield SimpleNamespace(kind="turn_error", error=REASON, retryable=self.retryable)
        else:
            yield SimpleNamespace(kind="turn_end")


def hourly(store, **kwargs):
    return store.create(
        name="Rotina",
        prompt="Faça o resumo",
        schedule={"kind": "interval", "minutes": 60},
        now=NOW - timedelta(hours=1),
        **kwargs,
    )


def tick(home, service, times, *, start=0):
    async def run():
        scheduler = Scheduler(home, service)
        for step in range(start, start + times):
            await scheduler.tick(now=NOW + timedelta(hours=step))

    asyncio.run(run())


def test_history_keeps_the_reason_given_to_the_user(tmp_path):
    store = JobStore(tmp_path)
    job = hourly(store)
    tick(tmp_path, Service(), 1)
    assert store.history(job["id"])[0]["error"] == REASON
    current = store.get(job["id"])
    assert (current["failure_streak"], current["last_failure"]) == (1, REASON)
    assert current["paused"] is False


@pytest.mark.parametrize(
    ("retryable", "limit"),
    [
        (False, PERMANENT_FAILURE_LIMIT),
        # De hora em hora, a janela de um dia termina depois da contagem mínima.
        (True, 1 + int(TRANSIENT_FAILURE_WINDOW.total_seconds() // 3600)),
    ],
)
def test_repeated_failures_pause_the_job_and_stop_spending(tmp_path, retryable, limit):
    store = JobStore(tmp_path)
    job = hourly(store)
    service = Service(retryable=retryable)
    tick(tmp_path, service, limit - 1)
    assert store.get(job["id"])["paused"] is False
    tick(tmp_path, service, 4, start=limit - 1)
    current = store.get(job["id"])
    assert service.turns == limit
    assert current["paused"] is True
    assert current["auto_paused_at"] is not None
    codes = [event["code"] for event in read_service_events(tmp_path)["events"]]
    assert codes.count("cron.auto_paused") == 1


def test_short_outage_does_not_pause_a_frequent_job(tmp_path):
    store = JobStore(tmp_path)
    job = store.create(
        name="Frequente",
        prompt="Verifique",
        schedule={"kind": "interval", "minutes": 5},
        now=NOW - timedelta(minutes=5),
    )
    service = Service(retryable=True)

    async def run():
        scheduler = Scheduler(tmp_path, service)
        for step in range(TRANSIENT_FAILURE_LIMIT + 5):
            await scheduler.tick(now=NOW + timedelta(minutes=5 * step))

    asyncio.run(run())
    assert service.turns > TRANSIENT_FAILURE_LIMIT
    assert store.get(job["id"])["paused"] is False


def test_streak_bookkeeping_error_keeps_the_real_outcome(tmp_path, monkeypatch):
    store = JobStore(tmp_path)
    job = hourly(store)

    def unavailable(*_args, **_kwargs):
        raise OSError("disco indisponível")

    monkeypatch.setattr(JobStore, "record_success", unavailable)
    monkeypatch.setattr(JobStore, "record_failure", unavailable)
    tick(tmp_path, Service(fails=False), 1)
    tick(tmp_path, Service(), 1, start=1)
    assert [row["status"] for row in store.history(job["id"])] == ["failed", "completed"]


def test_success_ends_the_streak(tmp_path):
    store = JobStore(tmp_path)
    job = hourly(store)
    tick(tmp_path, Service(), PERMANENT_FAILURE_LIMIT - 1)
    tick(tmp_path, Service(fails=False), 1, start=PERMANENT_FAILURE_LIMIT - 1)
    assert "failure_streak" not in store.get(job["id"])
    tick(tmp_path, Service(), 1, start=PERMANENT_FAILURE_LIMIT)
    assert store.get(job["id"])["paused"] is False


def test_resuming_gives_the_job_a_fresh_chance(tmp_path):
    store = JobStore(tmp_path)
    job = hourly(store)
    tick(tmp_path, Service(), PERMANENT_FAILURE_LIMIT)
    resumed = store.set_paused(job["id"], False)
    assert not {"failure_streak", "failing_since", "last_failure", "auto_paused_at"} & set(resumed)
    tick(tmp_path, Service(), 1, start=PERMANENT_FAILURE_LIMIT)
    assert store.get(job["id"])["paused"] is False


def test_exception_text_never_reaches_the_job(tmp_path):
    store = JobStore(tmp_path)
    job = hourly(store)
    tick(tmp_path, Service(raises=True), 1)
    assert "segredo-interno" not in str(store.get(job["id"]))
    assert "segredo-interno" not in str(store.history(job["id"]))


def test_job_removed_during_the_turn_does_not_break_the_tick(tmp_path):
    store = JobStore(tmp_path)
    job = hourly(store)

    class Removing(Service):
        async def stream(self, envelope):
            store.remove(job["id"])
            async for event in super().stream(envelope):
                yield event

    tick(tmp_path, Removing(), 1)
    assert store.list() == []
    assert store.history(job["id"])[0]["status"] == "failed"
