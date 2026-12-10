import time
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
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

    return repo.record_runtime_task(
        RuntimeTaskRequest(OWNER, project, REVISION, session_id, key, content, parent, depends_on),
        RuntimeTaskGrant("fixture-grant", "generation-1", 9999999999, True),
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
    child = admit(repo, "child", "child", parent=parent.id)
    sibling = admit(repo, "third", "sibling", parent=parent.id, depends_on=(child.id,))
    assert sibling.parent_id == parent.id and sibling.depends_on == (child.id,)
    with pytest.raises(RuntimeErrorInfo, match="pai"):
        admit(repo, "other", "cross", parent=parent.id, project=OTHER)
    with pytest.raises(RuntimeErrorInfo, match="pai"):
        admit(repo, "grandchild", "nested", parent=child.id)
    assert db.execute("SELECT COUNT(*) FROM runtime_turns").fetchone()[0] == 3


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
    store = RuntimeStore(tmp_path / "state.db")
    service = AgentRuntimeService(store, runtime, allowed_directories=(str(tmp_path),))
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
