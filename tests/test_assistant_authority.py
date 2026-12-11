import asyncio
import time
from contextlib import closing
from threading import Event, Semaphore

import pytest
from test_audit_target_authority import REV, catalog
from test_codex_adapter import async_test
from test_runtime_service import FakeRuntime

from kairos_runtime import RuntimeErrorInfo, RuntimeSession
from kairos_runtime import client as runtime_client
from kairos_runtime import host as runtime_host
from kairos_runtime.client import RuntimeClient
from kairos_runtime.host import _Host, serve_runtime
from kairos_runtime.service import AgentRuntimeService
from kairos_runtime.store import RuntimeStore
from kairos_state import connect, migrate
from kairos_state.repositories.runtime import RuntimeRepository
from kairos_tools.authorization import AuditAuthority, AuthorityDenied

OPERATOR = "web:operador"


@async_test
async def test_broker_limits_authority_reads_when_the_catalog_blocks(tmp_path, monkeypatch):
    monkeypatch.setattr(runtime_host, "_ASSISTANT_READER_LIMIT", 2, raising=False)
    entered = Semaphore(0)
    release = Event()

    class BlockedCatalog:
        def assistant_projects(self, principal, project):
            entered.release()
            release.wait(5)
            return ()

    path = tmp_path / "broker.sock"
    host = _Host(config=None, project_authority=BlockedCatalog())
    async with await asyncio.start_unix_server(host.handle, path=path):
        client = RuntimeClient(path)
        pending = [asyncio.create_task(client.assistant_projects()) for _ in range(2)]
        try:
            for _ in pending:
                assert await asyncio.to_thread(entered.acquire, True, 2)
            with pytest.raises(RuntimeErrorInfo) as failure:
                async with asyncio.timeout(1):
                    await client.assistant_projects()
            assert failure.value.code == "unavailable"
        finally:
            release.set()
            await asyncio.gather(*pending)


@async_test
async def test_configured_authority_remains_readable_with_runtime_disabled(
    projects, tmp_path, monkeypatch
):
    authority, _, (project, _) = projects
    monkeypatch.setenv("KAIROS_PROJECT_AUTHORITY_HOME", str(authority.home))
    authority.grant(
        OPERATOR, project, REV, expires=int(time.time()) + 120, action="view_assistant_project"
    )
    socket_path = tmp_path / "run" / "runtime.sock"
    task = asyncio.create_task(serve_runtime(tmp_path))
    client = RuntimeClient(socket_path)
    try:
        async with asyncio.timeout(5):
            while not socket_path.is_socket():
                await asyncio.sleep(0.01)
        assert (await client.status())["state"] == "disabled"
        assert await client.assistant_projects() == [{"id": project, "name": "same"}]
        with pytest.raises(RuntimeErrorInfo):
            await client.create_project(project, REV)
    finally:
        await client.aclose()
        task.cancel()
        await asyncio.gather(task, return_exceptions=True)


@async_test
async def test_authority_read_times_out_if_broker_never_answers(tmp_path, monkeypatch):
    monkeypatch.setattr(runtime_client, "_ASSISTANT_QUERY_TIMEOUT", 0.03, raising=False)
    socket_path = tmp_path / "broker.sock"

    async def hold(reader, writer):
        await reader.read()
        writer.close()
        await writer.wait_closed()

    async with await asyncio.start_unix_server(hold, path=socket_path):
        client = RuntimeClient(socket_path)
        with pytest.raises(RuntimeErrorInfo) as failure:
            async with asyncio.timeout(1):
                await client.assistant_projects()
        assert failure.value.code == "unavailable"


@async_test
async def test_broker_resolves_project_and_revision_without_export_access_in_web(
    projects, tmp_path
):
    authority, roots, (project, other) = projects
    expires = int(time.time()) + 120
    view = authority.grant(OPERATOR, project, REV, expires=expires, action="view_assistant_project")
    grant = authority.grant(OPERATOR, project, REV, expires=expires, action="bind_runtime_project")
    runtime = FakeRuntime()
    store = RuntimeStore(tmp_path / "state.db")
    service = AgentRuntimeService(
        store, runtime, allowed_directories=tuple(map(str, roots)), project_authority=authority
    )
    host = _Host(config=None, service=service, project_authority=authority)
    socket_path = tmp_path / "broker.sock"
    async with await asyncio.start_unix_server(host.handle, path=socket_path):
        client = RuntimeClient(socket_path)
        try:
            assert await client.assistant_projects() == [{"id": project, "name": "same"}]
            assert await client.assistant_revisions(project) == [REV]
            created = await client.create_project(project, REV, session_id="linked")
            assert created["sandbox_profile"] == "read_only"
            assert (await store.session_project("linked")).project == project
            with pytest.raises(RuntimeErrorInfo) as denied:
                await client.create_project(other, REV)
            assert denied.value.code == "project_not_found"
            authority.revoke(grant)
            with pytest.raises(RuntimeErrorInfo) as denied:
                await client.create_project(project, REV, session_id="after-revoke")
            assert denied.value.code == "project_not_found"
            assert runtime.creates == 1
            host.service = None
            assert await client.assistant_projects(project) == [{"id": project, "name": "same"}]
            authority.revoke(view)
            assert await client.assistant_projects(project) == []
        finally:
            await client.aclose()
            await service.aclose()


@pytest.fixture
def projects(tmp_path):
    private = tmp_path / "authority"
    private.mkdir(mode=0o700)
    authority = AuditAuthority(private)
    authority.initialize()
    roots = tuple(catalog(tmp_path / item, item.encode()) for item in ("first", "second"))
    ids = tuple(authority.register(root.parent.parent, REV) for root in roots)
    return authority, roots, ids


def test_read_scope_is_independent_and_revocable(projects):
    authority, _, (first, second) = projects
    expires = int(time.time()) + 120
    authority.grant(OPERATOR, first, REV, expires=expires)
    authority.grant(OPERATOR, first, REV, expires=expires, action="bind_runtime_project")
    authority.grant("web:other", second, REV, expires=expires, action="view_assistant_project")
    assert authority.assistant_projects(OPERATOR) == ()

    view = authority.grant(OPERATOR, first, REV, expires=expires, action="view_assistant_project")
    assert authority.assistant_projects(OPERATOR) == ({"id": first, "name": "same"},)
    assert authority.runtime_projects(OPERATOR, first) == (REV,)
    assert authority.runtime_projects(OPERATOR, second) == ()
    authority.revoke(view)
    assert authority.assistant_projects(OPERATOR) == ()
    assert authority.runtime_projects(OPERATOR, first) == (REV,)


def test_binding_fails_when_export_identity_changes(projects):
    authority, (root, _), (first, second) = projects
    expires = int(time.time()) + 120
    authority.grant(OPERATOR, first, REV, expires=expires, action="view_assistant_project")
    with pytest.raises(AuthorityDenied):
        authority.runtime_project(OPERATOR, first, REV)
    authority.grant(OPERATOR, first, REV, expires=expires, action="bind_runtime_project")
    with pytest.raises(AuthorityDenied):
        authority.runtime_project(OPERATOR, second, REV)

    bound = authority.runtime_project(OPERATOR, first, REV)
    assert (bound.principal, bound.project, bound.revision, bound.cwd) == (
        OPERATOR,
        first,
        REV,
        str(root),
    )
    assert (bound.device, bound.inode) == (root.stat().st_dev, root.stat().st_ino)

    root.rename(root.with_name("previous"))
    root.mkdir()
    with pytest.raises(AuthorityDenied):
        authority.runtime_project(OPERATOR, first, REV)


def test_runtime_binding_migrates_without_attributing_legacy_sessions(projects, tmp_path):
    authority, (root, _), (first, _) = projects
    authority.grant(
        OPERATOR, first, REV, expires=int(time.time()) + 120, action="bind_runtime_project"
    )
    bound = authority.runtime_project(OPERATOR, first, REV)
    db_path = tmp_path / "state.db"
    with closing(connect(db_path)) as db:
        migrate(db, target=11)
        repo = RuntimeRepository(db)
        repo.create_session(
            RuntimeSession("legacy", "codex", str(root), "read_only"),
            "web",
            allowed_directories=(str(root),),
        )
        migrate(db)
        repo.create_session(
            RuntimeSession("scoped", "codex", str(root), "read_only"),
            "web",
            allowed_directories=(str(root),),
            project=bound,
        )

    with closing(connect(db_path)) as db:
        repo = RuntimeRepository(db)
        assert repo.session_project("legacy") is None
        assert repo.session_project("scoped") == bound


def test_runtime_binding_rejects_different_directory_without_residue(projects, tmp_path):
    authority, (root, other), (first, _) = projects
    authority.grant(
        OPERATOR, first, REV, expires=int(time.time()) + 120, action="bind_runtime_project"
    )
    bound = authority.runtime_project(OPERATOR, first, REV)
    with closing(connect(tmp_path / "state.db")) as db:
        migrate(db)
        repo = RuntimeRepository(db)
        with pytest.raises(RuntimeErrorInfo):
            repo.create_session(
                RuntimeSession("wrong", "codex", str(other), "read_only"),
                "web",
                allowed_directories=(str(root), str(other)),
                project=bound,
            )
        assert not db.execute("SELECT 1 FROM sessions WHERE id='wrong'").fetchone()
