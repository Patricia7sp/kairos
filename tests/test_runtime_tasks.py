import time
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing, contextmanager
from threading import Barrier

import pytest
from runtime_support import capabilities
from test_codex_adapter import async_test
from test_runtime_service import FakeRuntime

from kairos_runtime import RuntimeErrorInfo, RuntimeSession
from kairos_runtime.service import AgentRuntimeService
from kairos_runtime.store import RuntimeStore
from kairos_state import connect, migrate
from kairos_state.repositories.runtime import RuntimeRepository
from kairos_tools.authorization import RuntimeProject

OWNER = "web:operador"
PROJECT = "8203afb2-6951-4892-89c7-adb7d963ad81"
OTHER = "ba0b24d2-58cf-4080-a214-e2ababa437de"
REVISION = "a" * 40


@pytest.fixture
def task_db(tmp_path):
    root = tmp_path / "export"
    root.mkdir()
    with closing(connect(tmp_path / "state.db")) as db:
        migrate(db, target=12)
        repo = RuntimeRepository(db)
        for session, project in (
            ("parent", PROJECT),
            ("child", PROJECT),
            ("third", PROJECT),
            ("grandchild", PROJECT),
            ("other", OTHER),
        ):
            bound = RuntimeProject(
                OWNER,
                project,
                REVISION,
                str(root),
                root.stat().st_dev,
                root.stat().st_ino,
                "identity",
            )
            repo.create_session(
                RuntimeSession(session, "codex", str(root), "read_only"),
                "web",
                allowed_directories=(str(root),),
                project=bound,
            )
            repo.bind_thread(session, f"thread-{session}", capabilities("text"))
        migrate(db)
        yield db, repo


def admit(
    repo,
    session_id,
    key,
    *,
    content="Resuma o snapshot de teste",
    parent=None,
    depends_on=(),
    project=PROJECT,
):
    from kairos_integration.task_contract import RuntimeTaskGrant, RuntimeTaskRequest
    from kairos_integration.task_scope import TaskScope

    scope = TaskScope(
        "read_only",
        {"read_file"},
        {f"snapshot:{project}:{REVISION}"},
        {"timeout_seconds": 60, "budget_children": 4, "budget_heavy_seconds": 600},
    )
    return repo.record_runtime_task(
        RuntimeTaskRequest(OWNER, project, REVISION, session_id, key, content, parent, depends_on),
        RuntimeTaskGrant("fixture-grant", "generation-1", 9999999999, True, scope),
    )


def test_runtime_task_links_canonical_turn_and_reuses_idempotency_key(task_db):
    db, repo = task_db
    task = admit(repo, "parent", "same")
    assert admit(repo, "parent", "same") == task
    assert repo.get_turn(task.turn_id)["session_id"] == "parent"
    assert db.execute("SELECT COUNT(*) FROM runtime_turns").fetchone()[0] == 1
    with pytest.raises(RuntimeErrorInfo, match="idempotência"):
        admit(repo, "parent", "same", content="outro objetivo")


def test_concurrent_task_retries_share_one_canonical_turn(task_db, tmp_path):
    db, _ = task_db
    barrier = Barrier(2, timeout=5)

    def submit():
        with closing(connect(tmp_path / "state.db")) as connection:
            barrier.wait()
            return admit(RuntimeRepository(connection), "parent", "same")

    with ThreadPoolExecutor(max_workers=2) as pool:
        first, second = list(pool.map(lambda _: submit(), range(2)))
    assert first == second
    assert db.execute("SELECT COUNT(*) FROM runtime_tasks").fetchone()[0] == 1
    assert db.execute("SELECT COUNT(*) FROM runtime_turns").fetchone()[0] == 1
    assert db.execute("SELECT COUNT(*) FROM messages").fetchone()[0] == 1


def test_runtime_task_reports_retryable_conflict_with_queued_turn(task_db):
    db, repo = task_db
    repo.admit("parent", "existing", "turno aguardando")
    with pytest.raises(RuntimeErrorInfo) as failure:
        admit(repo, "parent", "task")
    assert failure.value.code == "session_busy"
    assert failure.value.retryable
    assert db.execute("SELECT COUNT(*) FROM messages").fetchone()[0] == 1


def test_runtime_task_child_scope_depth_and_dependencies_are_checked(task_db):
    db, repo = task_db
    parent = admit(repo, "parent", "parent")
    # Filho runtime válido: recusado até haver enforcer dos limites no Codex.
    with pytest.raises(RuntimeErrorInfo, match="enforcer"):
        admit(repo, "child", "child", parent=parent.id)
    with pytest.raises(RuntimeErrorInfo, match="pai"):
        admit(repo, "other", "cross", parent=parent.id, project=OTHER)
    with pytest.raises(RuntimeErrorInfo, match="irmãs"):
        admit(repo, "third", "dependency", depends_on=(parent.id,))
    assert db.execute("SELECT COUNT(*) FROM runtime_turns").fetchone()[0] == 1


def test_failed_task_registration_rolls_back_turn_and_message(task_db):
    db, repo = task_db
    db.execute("""CREATE TRIGGER reject_task BEFORE INSERT ON runtime_tasks
                   BEGIN SELECT RAISE(ABORT, 'injected'); END""")
    with pytest.raises(RuntimeErrorInfo):
        admit(repo, "parent", "failure")
    assert db.execute("SELECT COUNT(*) FROM runtime_turns").fetchone()[0] == 0
    assert db.execute("SELECT COUNT(*) FROM messages").fetchone()[0] == 0


def test_failed_commit_releases_transaction_and_allows_retry(task_db):
    db, repo = task_db
    db.execute("""CREATE TRIGGER inject_invalid_dependency AFTER INSERT ON runtime_tasks
                   BEGIN
                     INSERT INTO runtime_task_dependencies VALUES (NEW.id, 'missing', 'invalid');
                   END""")
    db.execute("PRAGMA defer_foreign_keys=ON")
    with pytest.raises(RuntimeErrorInfo, match="vínculo de tarefa recusado"):
        admit(repo, "parent", "retry")
    assert not db.in_transaction
    assert db.execute("SELECT 1 FROM runtime_tasks").fetchone() is None
    assert db.execute("SELECT 1 FROM runtime_turns").fetchone() is None
    assert db.execute("SELECT 1 FROM messages").fetchone() is None
    db.execute("DROP TRIGGER inject_invalid_dependency")
    assert admit(repo, "parent", "retry").turn_id


def test_legacy_queue_and_dispatch_refuse_runtime_tasks(task_db):
    db, repo = task_db
    task = admit(repo, "parent", "gated")
    with pytest.raises(RuntimeErrorInfo, match="executor de tarefas"):
        repo.enqueue_runtime_turn(task.turn_id, time.time)
    assert (
        db.execute("SELECT 1 FROM runtime_queue WHERE turn_id=?", (task.turn_id,)).fetchone()
        is None
    )
    assert repo.transition(task.turn_id, "queued", "starting")
    with pytest.raises(RuntimeErrorInfo, match="executor de tarefas"):
        repo.dispatch(task.turn_id, "generation")
    assert repo.get_turn(task.turn_id)["send_state"] == "not_sent"


@async_test
async def test_legacy_recovery_leaves_task_unsent_after_reopening(task_db, tmp_path):
    db, repo = task_db
    task = admit(repo, "parent", "recovery")
    runtime = FakeRuntime()
    store, service = _service(tmp_path, runtime)
    try:
        await service.recover()
        assert (await store.get_turn(task.turn_id))["send_state"] == "not_sent"
        assert (
            db.execute("SELECT 1 FROM runtime_queue WHERE turn_id=?", (task.turn_id,)).fetchone()
            is None
        )
        assert not runtime.starts
    finally:
        await service.aclose()


class _StableAuthority:
    """Autoridade cujo vínculo vigente é exatamente o gravado na sessão."""

    def __init__(self, root, identity="identity"):
        self._root = root
        self._identity = identity

    @contextmanager
    def runtime_project_guard(self, principal, project, revision, *, lock_timeout=None):
        stat = self._root.stat()
        yield RuntimeProject(
            principal, project, revision, str(self._root), stat.st_dev, stat.st_ino, self._identity
        )


def _service(tmp_path, runtime):
    store = RuntimeStore(tmp_path / "state.db")
    root = tmp_path / "export"
    service = AgentRuntimeService(
        store, runtime, allowed_directories=(str(root),), project_authority=_StableAuthority(root)
    )
    return store, service


def _expire(db, task):
    with db:
        db.execute("UPDATE runtime_tasks SET deadline=1 WHERE id=?", (task.id,))


def _blocked_codes(db, turn_id):
    return [
        row[0]
        for row in db.execute(
            "SELECT json_extract(payload_json,'$.code') FROM runtime_events "
            "WHERE turn_id=? AND kind='task_blocked'",
            (turn_id,),
        )
    ]


def test_expiration_selects_only_the_active_task_of_the_requested_session(task_db):
    db, repo = task_db
    first = admit(repo, "parent", "first")
    other = admit(repo, "child", "other")
    _expire(db, other)
    assert repo.expired_undispatched_task("parent", time.time()) is None
    assert repo.expired_undispatched_task("child", time.time()) == other.turn_id
    _expire(db, first)
    assert repo.expired_undispatched_task("parent", time.time()) == first.turn_id
    assert repo.settle_undispatched_task(first.turn_id, time.time, cancel=False) == "failed"
    assert repo.expired_undispatched_task("parent", time.time()) is None


def test_settle_only_touches_undispatched_task_turns(task_db):
    db, repo = task_db
    task = admit(repo, "parent", "pending")
    assert repo.settle_undispatched_task(task.turn_id, time.time, cancel=False) is None
    assert repo.get_turn(task.turn_id)["state"] == "queued"
    legacy = repo.admit("child", "legacy", "turno comum")
    assert repo.settle_undispatched_task(legacy, time.time, cancel=True) is None
    assert repo.get_turn(legacy)["state"] == "queued"
    _expire(db, task)
    assert repo.settle_undispatched_task(task.turn_id, time.time, cancel=False) == "failed"
    turn = repo.get_turn(task.turn_id)
    assert (turn["state"], turn["send_state"]) == ("failed", "not_sent")
    assert _blocked_codes(db, task.turn_id) == ["deadline_exceeded"]
    assert repo.settle_undispatched_task(task.turn_id, time.time, cancel=True) is None


@async_test
async def test_cancel_of_undispatched_task_is_terminal_and_frees_session(task_db, tmp_path):
    db, repo = task_db
    task = admit(repo, "parent", "cancel")
    runtime = FakeRuntime()
    store, service = _service(tmp_path, runtime)
    try:
        with pytest.raises(RuntimeErrorInfo) as busy:
            await service.submit("parent", "outro turno", "busy")
        assert busy.value.code == "session_busy"
        await service.cancel("parent", task.turn_id)
        turn = await store.get_turn(task.turn_id)
        assert (turn["state"], turn["send_state"]) == ("cancelled", "not_sent")
        assert not runtime.starts
        assert _blocked_codes(db, task.turn_id) == []
        assert (await service.get("parent"))["state"] == "ready"
        assert await service.submit("parent", "outro turno", "after")
    finally:
        await service.aclose()


@async_test
async def test_end_with_undispatched_task_cancels_it_and_ends_session(task_db, tmp_path):
    _db, repo = task_db
    task = admit(repo, "parent", "end")
    runtime = FakeRuntime()
    store, service = _service(tmp_path, runtime)
    try:
        await service.end("parent")
        assert (await store.get_turn(task.turn_id))["state"] == "cancelled"
        assert (await service.get("parent"))["state"] == "ended"
        assert not runtime.starts
    finally:
        await service.aclose()


@async_test
async def test_expired_task_fails_before_dispatch_on_submit_and_recovery(task_db, tmp_path):
    db, repo = task_db
    expired = admit(repo, "parent", "expired")
    stale = admit(repo, "child", "stale")
    _expire(db, expired)
    _expire(db, stale)
    runtime = FakeRuntime()
    store, service = _service(tmp_path, runtime)
    try:
        assert await service.submit("parent", "novo turno", "after-deadline")
        assert (await store.get_turn(expired.turn_id))["state"] == "failed"
        assert _blocked_codes(db, expired.turn_id) == ["deadline_exceeded"]
        assert (await store.get_turn(stale.turn_id))["state"] == "queued"
        await service.recover()
        assert (await store.get_turn(stale.turn_id))["state"] == "failed"
        assert _blocked_codes(db, stale.turn_id) == ["deadline_exceeded"]
        started = {turn_id for _session, turn_id, _content in runtime.starts}
        assert not started & {expired.turn_id, stale.turn_id}
    finally:
        await service.aclose()


@async_test
async def test_bound_session_without_configured_authority_is_unavailable(task_db, tmp_path):
    runtime = FakeRuntime()
    store = RuntimeStore(tmp_path / "state.db")
    service = AgentRuntimeService(store, runtime, allowed_directories=(str(tmp_path / "export"),))
    try:
        with pytest.raises(RuntimeErrorInfo) as failure:
            await service.submit("parent", "turno sem autoridade", "no-authority")
        assert failure.value.code == "unavailable"
        assert await store.nonterminal_turns() == ()
    finally:
        await service.aclose()


@pytest.mark.parametrize("evidence", ["lease", "queue", "dispatch"])
def test_settle_refuses_task_turn_with_dispatch_evidence(task_db, evidence):
    db, repo = task_db
    task = admit(repo, "parent", f"evidence-{evidence}")
    now = time.time()
    if evidence == "dispatch":
        repo.append(task.turn_id, f"dispatching:{task.turn_id}", "dispatching", {"generation": "g"})
    else:
        with db:
            if evidence == "lease":
                db.execute(
                    "INSERT INTO runtime_directory_leases(canonical_cwd,turn_id,holder,generation,"
                    "acquired_at,expires_at,created_at,updated_at) VALUES (?,?,?,?,?,?,?,?)",
                    ("/lease", task.turn_id, "holder", 1, now, now + 60, now, now),
                )
            else:
                db.execute(
                    "INSERT INTO runtime_queue(turn_id,canonical_cwd,state,created_at,updated_at) "
                    "VALUES (?,?,'waiting',?,?)",
                    (task.turn_id, "/queue", now, now),
                )
    _expire(db, task)
    for cancel in (True, False):
        assert repo.settle_undispatched_task(task.turn_id, time.time, cancel=cancel) is None
    turn = repo.get_turn(task.turn_id)
    assert (turn["state"], turn["send_state"]) == ("queued", "not_sent")


@async_test
async def test_changed_export_refuses_admission_and_emits_event(task_db, tmp_path, monkeypatch):
    from kairos_security.events import read_security_events

    home = tmp_path / "broker-home"
    monkeypatch.setenv("KAIROS_HOME", str(home))
    store = RuntimeStore(tmp_path / "state.db")
    root = tmp_path / "export"
    service = AgentRuntimeService(
        store,
        FakeRuntime(),
        allowed_directories=(str(root),),
        project_authority=_StableAuthority(root, identity="re-exported"),
    )
    try:
        with pytest.raises(RuntimeErrorInfo) as denied:
            await service.submit("parent", "turno", "changed-export")
        assert denied.value.code == "project_not_found"
        assert await store.nonterminal_turns() == ()
    finally:
        await service.aclose()
    (event,) = [
        event
        for event in read_security_events(home)["events"]
        if event["code"] == "runtime.project_denied"
    ]
    assert (event["session_id"], event["project_id"], event["reason"]) == (
        "parent",
        PROJECT,
        "export_changed",
    )
