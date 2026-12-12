import asyncio
import time
from contextlib import asynccontextmanager, closing

import pytest
from anyio.from_thread import start_blocking_portal
from fastapi.testclient import TestClient
from runtime_support import capabilities
from starlette.websockets import WebSocketDisconnect
from test_assistant_authority import OPERATOR
from test_audit_target_authority import REV
from test_runtime_service import FakeRuntime

from kairos_integration.task_contract import RuntimeTaskGrant, RuntimeTaskRequest
from kairos_runtime import RuntimeEvent, RuntimeSession
from kairos_runtime.client import RuntimeClient
from kairos_runtime.host import _Host
from kairos_runtime.service import AgentRuntimeService
from kairos_runtime.store import RuntimeStore
from kairos_security.events import read_security_events
from kairos_state import connect, migrate
from kairos_state.repositories.runtime import RuntimeRepository
from kairos_web import server

pytest_plugins = ("test_assistant_authority",)


@pytest.fixture
def assistant_broker(projects, tmp_path, app_state_patcher):
    authority, roots, _ = projects
    runtime_store = RuntimeStore(tmp_path / "state.db")
    socket_path = tmp_path / "broker.sock"

    class Runtime(FakeRuntime):
        async def cancel_turn(self, session, external_turn_id):
            await self.events.put({"kind": "turn", "payload": {"state": "cancelled"}})

    @asynccontextmanager
    async def run():
        runtime = Runtime()
        service = AgentRuntimeService(
            runtime_store,
            runtime,
            allowed_directories=tuple(map(str, roots)),
            project_authority=authority,
        )
        host = _Host(config=None, service=service, project_authority=authority)
        async with await asyncio.start_unix_server(host.handle, path=socket_path):
            try:
                yield runtime
            finally:
                await service.aclose()

    app_state_patcher.set(server.app.state, "kairos_home", tmp_path)
    client = RuntimeClient(socket_path)
    app_state_patcher.set(server.app.state, "runtime_client", client)
    with start_blocking_portal() as portal, portal.wrap_async_context_manager(run()) as runtime:
        yield client, runtime


@pytest.fixture
def bound_project_sessions(projects, tmp_path, assistant_broker):
    authority, roots, (first, second) = projects
    expires = int(time.time()) + 120
    view = authority.grant(OPERATOR, first, REV, expires=expires, action="view_assistant_project")
    with closing(connect(tmp_path / "state.db")) as db:
        migrate(db)
        repo = RuntimeRepository(db)
        for name, root, project in (
            ("one", roots[0], first),
            ("two", roots[1], second),
            ("legacy", roots[0], None),
        ):
            binding = None
            if project:
                authority.grant(
                    OPERATOR, project, REV, expires=expires, action="bind_runtime_project"
                )
                binding = authority.runtime_project(OPERATOR, project, REV)
            repo.create_session(
                RuntimeSession(name, "codex", str(root), "read_only"),
                "web",
                allowed_directories=(str(root),),
                project=binding,
            )
            repo.bind_thread(name, f"thread-{name}", capabilities("text"))
            if name == "one":
                task = repo.record_runtime_task(
                    RuntimeTaskRequest(OPERATOR, project, REV, name, "task", "conteúdo interno"),
                    RuntimeTaskGrant("internal-task-grant", "test-generation", expires, False),
                )
            else:
                repo.admit(name, "first", "conteúdo interno")

    return view, task


def test_overview_reads_only_bound_project_and_revalidates_grant(
    projects, bound_project_sessions, assistant_broker, app_state_patcher
):
    authority, roots, (first, second) = projects
    view, task = bound_project_sessions
    client = TestClient(server.app)
    offer = f"/api/assistant/projects/{first}/overview"
    assert client.get(offer).status_code == 401
    client.cookies.set(server.SESSION_COOKIE, server.SESSION_TOKEN)
    assert client.get("/api/assistant/projects").json()["projects"] == [
        {"id": first, "name": "same"}
    ]
    response = client.get(offer, params={"time_zone": "America/Sao_Paulo"})
    assert response.status_code == 200
    assert response.headers["cache-control"] == "no-store"
    body = response.json()
    assert body["schema_version"] == 1
    assert body["period"]["time_zone"] == "America/Sao_Paulo"
    source = body["sources"]["runtime"]
    assert source["coverage"] == "bound_runtime_sessions_only"
    assert [item["session_id"] for item in source["items"]] == ["one"]
    assert source["items"][0]["task"] == {
        "id": task.id,
        "parent_id": None,
        "dispatch_unavailable": True,
    }
    assert "internal-task-grant" not in response.text
    assert "conteúdo interno" not in response.text and str(roots[0]) not in response.text
    assert body["sources"]["audit"]["reason"] == "source_not_integrated"
    inaccessible = client.get(f"/api/assistant/projects/{second}/overview")
    assert inaccessible.status_code == 404
    link = source["items"][0]["href"]
    assert client.get(link, follow_redirects=False).status_code == 307
    assert client.get("/api/sessions/one/messages").status_code == 200
    detail = client.get("/api/sessions/one")
    assert detail.json()["project"] == {"id": first, "revision": REV}
    assert str(roots[0]) not in detail.text
    assert detail.json()["cwd"] is None and detail.json()["canonical_cwd"] is None
    assert client.get("/api/sessions/two").status_code == 404
    assert client.get("/api/sessions", params={"q": "conteúdo interno"}).json()["total"] == 2
    assert client.post("/api/sessions/one/shares", json={}).status_code == 404

    class Runtime(RuntimeClient):
        async def subscribe(self, session_id, _cursor):
            yield RuntimeEvent(1, "first", session_id, task.turn_id, 1, "v1:one:1", "text", {})
            authority.revoke(view)
            yield RuntimeEvent(1, "second", session_id, task.turn_id, 2, "v1:one:2", "text", {})

    broker, _ = assistant_broker
    app_state_patcher.set(server.app.state, "runtime_client", Runtime(broker.socket_path))
    ticket = client.post("/api/auth/ws-ticket").json()["ticket"]
    with client.websocket_connect(f"/ws/runtime?token={ticket}") as ws:
        ws.send_json({"type": "subscribe", "session_id": "one"})
        assert ws.receive_json()["event_id"] == "first"
        with pytest.raises(WebSocketDisconnect) as disconnected:
            ws.receive_json()
        assert disconnected.value.code == 1008
    denied = client.get(offer)
    assert denied.status_code == 404 and denied.json() == inaccessible.json()
    for path in (
        link,
        "/api/sessions/one",
        "/api/sessions/one/messages",
        "/api/runtime/sessions/one/changes",
    ):
        assert client.get(path, follow_redirects=False).status_code == 404
    assert client.get("/api/sessions", params={"q": "conteúdo interno"}).json()["total"] == 1
    assert (
        client.post(
            "/api/runtime/sessions/one/turns",
            json={"content": "teste", "idempotency_key": "denied"},
        ).status_code
        == 404
    )


def test_bad_export_does_not_hide_other_projects(projects, bound_project_sessions):
    authority, (first_root, _), (first, second) = projects
    authority.grant(
        OPERATOR, second, REV, expires=int(time.time()) + 120, action="view_assistant_project"
    )
    first_root.rename(first_root.with_name("previous"))
    first_root.mkdir()

    client = TestClient(server.app)
    client.cookies.set(server.SESSION_COOKIE, server.SESSION_TOKEN)
    projects_response = client.get("/api/assistant/projects")
    assert projects_response.status_code == 200
    assert projects_response.json()["projects"] == [{"id": second, "name": "same"}]
    assert client.get(f"/api/assistant/projects/{first}/overview").status_code == 404
    assert client.get("/api/sessions/two/messages").status_code == 200
    assert client.get("/api/sessions/one/messages").status_code == 404
    assert {row["id"] for row in client.get("/api/sessions").json()["sessions"]} == {
        "legacy",
        "two",
    }


def test_broker_unavailable_hides_bound_sessions_only(
    bound_project_sessions, tmp_path, app_state_patcher
):
    app_state_patcher.set(
        server.app.state, "runtime_client", RuntimeClient(tmp_path / "missing.sock")
    )
    client = TestClient(server.app)
    client.cookies.set(server.SESSION_COOKIE, server.SESSION_TOKEN)
    assert client.get("/api/assistant/projects").status_code == 503
    assert client.get("/api/assistant/projects/unavailable/revisions").status_code == 503
    assert client.get("/api/sessions/one/messages").status_code == 503
    assert client.get("/api/sessions/legacy/messages").status_code == 200
    assert [row["id"] for row in client.get("/api/sessions").json()["sessions"]] == ["legacy"]
    ticket = client.post("/api/auth/ws-ticket").json()["ticket"]
    with client.websocket_connect(f"/ws/runtime?token={ticket}") as ws:
        ws.send_json({"type": "subscribe", "session_id": "one"})
        with pytest.raises(WebSocketDisconnect) as disconnected:
            ws.receive_json()
        assert disconnected.value.code == 1013


def test_revoked_view_still_allows_owner_to_stop_active_runtime(
    projects, bound_project_sessions, assistant_broker, tmp_path, monkeypatch
):
    authority, _, (_, project) = projects
    _, other_task = bound_project_sessions
    view = authority.grant(
        OPERATOR, project, REV, expires=int(time.time()) + 120, action="view_assistant_project"
    )
    origin = "https://kairos.test"
    monkeypatch.setenv("KAIROS_ASSISTANT_ORIGIN", origin)

    broker, _ = assistant_broker
    store = RuntimeStore(tmp_path / "state.db")

    async def start():
        async with asyncio.timeout(5):
            turn_id = await broker.submit("two", "conteúdo interno", "first")
            while (await store.get_turn(turn_id))["send_state"] != "confirmed":
                await asyncio.sleep(0.01)
        return turn_id

    with TestClient(server.app) as client:
        turn = client.portal.call(start)
        authority.revoke(view)
        control = "/api/runtime/sessions/two"
        payload = {"turn_id": turn}
        trusted = {"origin": origin}
        assert client.post(f"{control}/cancel", json=payload).status_code == 401
        header_only = {**trusted, server.TOKEN_HEADER: server.SESSION_TOKEN}
        assert (
            client.post(f"{control}/cancel", headers=header_only, json=payload).status_code == 404
        )
        client.cookies.set(server.SESSION_COOKIE, server.SESSION_TOKEN)
        assert client.get("/api/sessions/two/messages").status_code == 404
        assert client.post(f"{control}/cancel", json=payload).status_code == 403
        assert client.post(f"{control}/end").status_code == 403
        origin_refusals = read_security_events(
            tmp_path, limit=5000, codes=frozenset({"auth.denied"})
        )["events"]
        assert sorted(
            event["target_ref"] for event in origin_refusals if event["reason"] == "origin_mismatch"
        ) == [
            "route:api.runtime.sessions.-session_id.cancel",
            "route:api.runtime.sessions.-session_id.end",
        ]
        wrong_turn = client.post(
            f"{control}/cancel", headers=trusted, json={"turn_id": other_task.turn_id}
        )
        assert wrong_turn.status_code == 422
        response = client.post(f"{control}/cancel", headers=trusted, json=payload)
        assert response.status_code == 200
        assert client.portal.call(store.get_turn, turn)["state"] == "cancelled"
        end = client.post(f"{control}/end", headers=trusted)
        assert end.status_code == 200
        assert client.portal.call(broker.get, "two")["state"] == "ended"
        assert client.get("/api/sessions/two").status_code == 404


def test_scoped_runtime_creation_passes_only_authorized_selectors(
    projects, assistant_broker, monkeypatch
):
    authority, roots, (project, _) = projects
    expires = int(time.time()) + 120
    grant = authority.grant(OPERATOR, project, REV, expires=expires, action="bind_runtime_project")
    _, runtime = assistant_broker
    monkeypatch.setenv("KAIROS_ASSISTANT_ORIGIN", "https://kairos.test")
    client = TestClient(server.app)
    client.cookies.set(server.SESSION_COOKIE, server.SESSION_TOKEN)
    payload = {"project_id": project, "revision": REV}
    headers = {"origin": "https://kairos.test"}

    assert client.post("/api/runtime/sessions", json=payload).status_code == 403
    assert (
        client.post(
            "/api/runtime/sessions", headers=headers, json={**payload, "cwd": "/tmp"}
        ).status_code
        == 422
    )
    accepted = client.post("/api/runtime/sessions", headers=headers, json=payload)
    assert accepted.status_code == 200 and accepted.json()["sandbox"] == "read_only"
    assert grant not in accepted.text
    created = accepted.json()
    assert created["project"] == {"id": project, "revision": REV}
    assert created["cwd"] is None and created["canonical_cwd"] is None
    assert str(roots[0]) not in accepted.text
    authority.revoke(grant)
    assert client.post("/api/runtime/sessions", headers=headers, json=payload).status_code == 404
    assert runtime.creates == 1


def test_direct_socket_submit_revalidates_bound_project(projects, assistant_broker, tmp_path):
    from kairos_runtime import RuntimeErrorInfo

    authority, roots, (first, _) = projects
    expires = int(time.time()) + 120
    bind = authority.grant(OPERATOR, first, REV, expires=expires, action="bind_runtime_project")
    with closing(connect(tmp_path / "state.db")) as db:
        migrate(db)
        repo = RuntimeRepository(db)
        repo.create_session(
            RuntimeSession("bound", "codex", str(roots[0]), "read_only"),
            "web",
            allowed_directories=(str(roots[0]),),
            project=authority.runtime_project(OPERATOR, first, REV),
        )
        repo.bind_thread("bound", "thread-bound", capabilities("text"))
    authority.revoke(bind)
    broker, _ = assistant_broker
    store = RuntimeStore(tmp_path / "state.db")

    async def submit(key):
        async with asyncio.timeout(5):
            return await broker.submit("bound", "conteúdo interno", key)

    with start_blocking_portal() as portal:
        with pytest.raises(RuntimeErrorInfo) as denied:
            portal.call(submit, "revoked")
        assert denied.value.code == "project_not_found"
        assert portal.call(store.nonterminal_turns) == ()
        authority.grant(OPERATOR, first, REV, expires=expires, action="bind_runtime_project")
        assert portal.call(submit, "renewed")


def _bound_session(authority, roots, project, tmp_path, name="bound"):
    with closing(connect(tmp_path / "state.db")) as db:
        migrate(db)
        repo = RuntimeRepository(db)
        repo.create_session(
            RuntimeSession(name, "codex", str(roots[0]), "read_only"),
            "web",
            allowed_directories=(str(roots[0]),),
            project=authority.runtime_project(OPERATOR, project, REV),
        )
        repo.bind_thread(name, f"thread-{name}", capabilities("text"))


def test_repeated_key_after_revocation_returns_original_turn(projects, assistant_broker, tmp_path):
    from kairos_runtime import RuntimeErrorInfo

    authority, roots, (first, _) = projects
    bind = authority.grant(
        OPERATOR, first, REV, expires=int(time.time()) + 120, action="bind_runtime_project"
    )
    _bound_session(authority, roots, first, tmp_path)
    broker, _ = assistant_broker

    async def submit(key):
        async with asyncio.timeout(5):
            return await broker.submit("bound", "conteúdo interno", key)

    with start_blocking_portal() as portal:
        original = portal.call(submit, "accepted")
        authority.revoke(bind)
        assert portal.call(submit, "accepted") == original
        with pytest.raises(RuntimeErrorInfo) as denied:
            portal.call(submit, "new-key")
        assert denied.value.code == "project_not_found"


def test_concurrent_revocation_cannot_slip_between_check_and_admission(
    projects, assistant_broker, tmp_path, monkeypatch
):
    import threading

    authority, roots, (first, _) = projects
    bind = authority.grant(
        OPERATOR, first, REV, expires=int(time.time()) + 120, action="bind_runtime_project"
    )
    _bound_session(authority, roots, first, tmp_path)
    broker, _ = assistant_broker
    observed = []
    admit_turn = RuntimeRepository._admit_turn

    def revoke_during_admission(repo, session_id, key, content):
        revoker = threading.Thread(target=authority.revoke, args=(bind,), daemon=True)
        revoker.start()
        revoker.join(0.5)
        observed.append(revoker.is_alive())
        return admit_turn(repo, session_id, key, content)

    monkeypatch.setattr(RuntimeRepository, "_admit_turn", revoke_during_admission)

    async def submit():
        async with asyncio.timeout(10):
            return await broker.submit("bound", "conteúdo interno", "racing")

    with start_blocking_portal() as portal:
        portal.call(submit)
    # A revogação concorrente espera a admissão terminar: nunca a precede.
    assert observed == [True]


def test_socket_session_reads_omit_export_path_of_bound_session(
    projects, assistant_broker, tmp_path
):
    authority, roots, (first, _) = projects
    authority.grant(
        OPERATOR, first, REV, expires=int(time.time()) + 120, action="bind_runtime_project"
    )
    _bound_session(authority, roots, first, tmp_path)
    broker, _ = assistant_broker

    async def read():
        async with asyncio.timeout(5):
            created = await broker.create_project(first, REV)
            return created, await broker.get("bound"), await broker.get(created["session_id"])

    with start_blocking_portal() as portal:
        responses = portal.call(read)
    for response in responses:
        assert response["project_id"] == first
        assert response["requested_cwd"] is None and response["canonical_cwd"] is None
        assert str(roots[0]) not in repr(response)


def test_bound_admission_gives_up_on_busy_authority_lock(
    projects, assistant_broker, tmp_path, monkeypatch
):
    import fcntl
    import os

    from kairos_runtime import RuntimeErrorInfo
    from kairos_runtime import store as runtime_store
    from kairos_tools.audit_store import LOCK

    authority, roots, (first, _) = projects
    authority.grant(
        OPERATOR, first, REV, expires=int(time.time()) + 120, action="bind_runtime_project"
    )
    _bound_session(authority, roots, first, tmp_path)
    with closing(connect(tmp_path / "state.db")) as db:
        repo = RuntimeRepository(db)
        repo.create_session(
            RuntimeSession("legacy", "codex", str(roots[1]), "read_only"),
            "web",
            allowed_directories=(str(roots[1]),),
        )
        repo.bind_thread("legacy", "thread-legacy", capabilities("text"))
    monkeypatch.setattr(runtime_store, "AUTHORITY_LOCK_TIMEOUT", 0.3)
    broker, _ = assistant_broker

    async def submit(session, key):
        async with asyncio.timeout(5):
            return await broker.submit(session, "conteúdo interno", key)

    holder = os.open(authority.home / LOCK, os.O_RDWR)
    try:
        fcntl.flock(holder, fcntl.LOCK_EX)
        with start_blocking_portal() as portal:
            started = time.monotonic()
            with pytest.raises(RuntimeErrorInfo) as busy:
                portal.call(submit, "bound", "while-locked")
            assert time.monotonic() - started < 3
            assert busy.value.code == "unavailable" and busy.value.retryable
            assert portal.call(submit, "legacy", "legacy-unaffected")
            fcntl.flock(holder, fcntl.LOCK_UN)
            assert portal.call(submit, "bound", "after-release")
    finally:
        os.close(holder)


def test_bound_admission_with_missing_authority_home_is_unavailable(
    projects, assistant_broker, tmp_path
):
    import shutil

    from kairos_runtime import RuntimeErrorInfo

    authority, roots, (first, _) = projects
    authority.grant(
        OPERATOR, first, REV, expires=int(time.time()) + 120, action="bind_runtime_project"
    )
    _bound_session(authority, roots, first, tmp_path)
    moved = authority.home.with_name("authority-moved")
    shutil.move(authority.home, moved)
    broker, _ = assistant_broker

    async def submit():
        async with asyncio.timeout(5):
            return await broker.submit("bound", "conteúdo interno", "missing-home")

    with start_blocking_portal() as portal, pytest.raises(RuntimeErrorInfo) as failure:
        portal.call(submit)
    assert failure.value.code == "unavailable"


def test_bound_creation_with_missing_authority_home_is_unavailable(projects, assistant_broker):
    import shutil

    from kairos_runtime import RuntimeErrorInfo

    authority, _roots, (first, _) = projects
    authority.grant(
        OPERATOR, first, REV, expires=int(time.time()) + 120, action="bind_runtime_project"
    )
    shutil.move(authority.home, authority.home.with_name("authority-moved"))
    broker, _ = assistant_broker

    async def create():
        async with asyncio.timeout(5):
            return await broker.create_project(first, REV)

    with start_blocking_portal() as portal, pytest.raises(RuntimeErrorInfo) as failure:
        portal.call(create)
    assert failure.value.code == "unavailable"


def _security_events(home, code):
    from kairos_security.events import read_security_events

    return [event for event in read_security_events(home)["events"] if event["code"] == code]


def test_bound_submit_and_creation_denials_emit_security_events(
    projects, assistant_broker, tmp_path, monkeypatch
):
    from kairos_runtime import RuntimeErrorInfo

    authority, roots, (first, second) = projects
    broker_home = tmp_path / "broker-home"
    monkeypatch.setenv("KAIROS_HOME", str(broker_home))
    bind = authority.grant(
        OPERATOR, first, REV, expires=int(time.time()) + 120, action="bind_runtime_project"
    )
    _bound_session(authority, roots, first, tmp_path)
    authority.revoke(bind)
    broker, _ = assistant_broker

    async def submit():
        async with asyncio.timeout(5):
            return await broker.submit("bound", "conteúdo interno", "denied")

    async def create():
        async with asyncio.timeout(5):
            return await broker.create_project(second, REV)

    with start_blocking_portal() as portal:
        for call in (submit, create):
            with pytest.raises(RuntimeErrorInfo) as denied:
                portal.call(call)
            assert denied.value.code == "project_not_found"

    (submitted,) = _security_events(broker_home, "runtime.project_denied")
    assert (submitted["session_id"], submitted["project_id"]) == ("bound", first)
    assert (submitted["result"], submitted["reason"]) == ("denied", "grant_unavailable")
    (created,) = _security_events(broker_home, "assistant.project_denied")
    assert (created["reason"], created["project_id"]) == ("bind_refused", None)
    journal = "".join(path.read_text() for path in broker_home.rglob("*") if path.is_file())
    assert str(roots[0]) not in journal and "conteúdo interno" not in journal


def test_web_read_denial_emits_global_security_event(projects, bound_project_sessions, tmp_path):
    _authority, roots, (_first, second) = projects
    client = TestClient(server.app)
    client.cookies.set(server.SESSION_COOKIE, server.SESSION_TOKEN)
    assert client.get(f"/api/assistant/projects/{second}/overview").status_code == 404
    assert client.get("/api/sessions/two/messages").status_code == 404
    events = _security_events(tmp_path, "assistant.project_denied")
    assert {(event["reason"], event["target_ref"]) for event in events} == {
        ("read_refused", "assistant:overview"),
        ("read_refused", "assistant:session"),
    }
    assert all(event["project_id"] is None and event["session_id"] is None for event in events)
    journal = "".join(path.read_text() for path in (tmp_path / "logs").rglob("*") if path.is_file())
    assert second not in journal and str(roots[1]) not in journal


def _legacy_session(roots, tmp_path, name):
    with closing(connect(tmp_path / "state.db")) as db:
        migrate(db)
        repo = RuntimeRepository(db)
        repo.create_session(
            RuntimeSession(name, "codex", str(roots[1]), "read_only"),
            "web",
            allowed_directories=(str(roots[1]),),
        )
        repo.bind_thread(name, f"thread-{name}", capabilities("text"))


def test_busy_authority_lock_never_stalls_legacy_sessions(
    projects, assistant_broker, tmp_path, monkeypatch
):
    import fcntl
    import os

    from kairos_runtime import RuntimeErrorInfo
    from kairos_runtime import store as runtime_store
    from kairos_tools.audit_store import LOCK

    authority, roots, (first, _) = projects
    authority.grant(
        OPERATOR, first, REV, expires=int(time.time()) + 120, action="bind_runtime_project"
    )
    _bound_session(authority, roots, first, tmp_path)
    for name in ("legacy-a", "legacy-b"):
        _legacy_session(roots, tmp_path, name)
    monkeypatch.setattr(runtime_store, "AUTHORITY_LOCK_TIMEOUT", 1.5)
    broker, _ = assistant_broker

    async def quickly(operation):
        started = time.monotonic()
        async with asyncio.timeout(5):
            result = await operation
        return result, time.monotonic() - started

    async def scenario():
        bound_submit = asyncio.create_task(broker.submit("bound", "conteúdo", "busy-submit"))
        bound_create = asyncio.create_task(broker.create_project(first, REV))
        await asyncio.sleep(0.2)
        turn, submit_delay = await quickly(broker.submit("legacy-a", "conteúdo", "legacy"))
        _, get_delay = await quickly(broker.get("legacy-a"))
        _, cancel_delay = await quickly(broker.cancel("legacy-a", turn))
        _, end_delay = await quickly(broker.end("legacy-b"))
        outcomes = []
        for task in (bound_submit, bound_create):
            started = time.monotonic()
            with pytest.raises(RuntimeErrorInfo) as busy:
                async with asyncio.timeout(5):
                    await task
            outcomes.append((busy.value.code, busy.value.retryable, time.monotonic() - started))
        return [submit_delay, get_delay, cancel_delay, end_delay], outcomes

    holder = os.open(authority.home / LOCK, os.O_RDWR)
    try:
        fcntl.flock(holder, fcntl.LOCK_EX)
        with start_blocking_portal() as portal:
            delays, outcomes = portal.call(scenario)
    finally:
        os.close(holder)
    assert max(delays) < 1.0, delays
    assert [(code, retryable) for code, retryable, _ in outcomes] == [
        ("unavailable", True),
        ("unavailable", True),
    ]


def test_concurrent_bound_creation_and_admission_do_not_deadlock(
    projects, assistant_broker, tmp_path
):
    authority, roots, (first, _) = projects
    authority.grant(
        OPERATOR, first, REV, expires=int(time.time()) + 120, action="bind_runtime_project"
    )
    names = [f"bound-{index}" for index in range(4)]
    for name in names:
        _bound_session(authority, roots, first, tmp_path, name=name)
    broker, _ = assistant_broker

    async def scenario():
        async with asyncio.timeout(20):
            return await asyncio.gather(
                *(broker.submit(name, "conteúdo", "parallel") for name in names),
                *(broker.create_project(first, REV) for _ in range(4)),
            )

    with start_blocking_portal() as portal:
        results = portal.call(scenario)
    assert len(results) == 8 and all(results)


def test_denial_events_are_written_off_the_event_loop(
    projects, bound_project_sessions, assistant_broker, tmp_path, monkeypatch
):
    import uuid

    from kairos_runtime import RuntimeErrorInfo
    from kairos_security import events as security_events

    _authority, _roots, (_first, second) = projects
    original = security_events.emit_security_event
    on_loop = []

    def recording(code, **kwargs):
        try:
            asyncio.get_running_loop()
            on_loop.append(code)
        except RuntimeError:
            pass
        return original(code, **kwargs)

    monkeypatch.setattr(security_events, "emit_security_event", recording)
    broker, _ = assistant_broker
    client = TestClient(server.app)
    client.cookies.set(server.SESSION_COOKIE, server.SESSION_TOKEN)
    assert client.get(f"/api/assistant/projects/{second}/overview").status_code == 404
    assert client.get(f"/api/assistant/projects/{second}/revisions").status_code == 404
    assert client.get("/api/sessions/two/messages").status_code == 404

    async def create():
        async with asyncio.timeout(5):
            return await broker.create_project(str(uuid.uuid4()), REV)

    with start_blocking_portal() as portal, pytest.raises(RuntimeErrorInfo):
        portal.call(create)
    assert on_loop == []


def test_busy_authority_is_retryable_at_store_and_service(projects, tmp_path, monkeypatch):
    import fcntl
    import os

    from kairos_runtime import RuntimeErrorInfo
    from kairos_tools.audit_store import LOCK

    authority, roots, (first, _) = projects
    authority.grant(
        OPERATOR, first, REV, expires=int(time.time()) + 120, action="bind_runtime_project"
    )
    _bound_session(authority, roots, first, tmp_path)
    store = RuntimeStore(tmp_path / "state.db", authority_lock_timeout=0.2)
    service = AgentRuntimeService(
        store, FakeRuntime(), allowed_directories=(str(roots[0]),), project_authority=authority
    )

    async def attempts():
        failures = []
        for operation in (
            lambda: store.admit("bound", "conteúdo", "busy", project_authority=authority),
            lambda: service.create_project(first, REV),
        ):
            with pytest.raises(RuntimeErrorInfo) as busy:
                await operation()
            failures.append((busy.value.code, busy.value.retryable))
        await service.aclose()
        return failures

    holder = os.open(authority.home / LOCK, os.O_RDWR)
    try:
        fcntl.flock(holder, fcntl.LOCK_EX)
        assert asyncio.run(attempts()) == [("unavailable", True), ("unavailable", True)]
    finally:
        os.close(holder)


def _read_denials(home):
    return sorted(
        event["target_ref"] for event in _security_events(home, "assistant.project_denied")
    )


def test_revisions_denial_emits_read_event(projects, bound_project_sessions, tmp_path):
    _authority, _roots, (_first, second) = projects
    client = TestClient(server.app)
    client.cookies.set(server.SESSION_COOKIE, server.SESSION_TOKEN)
    assert client.get(f"/api/assistant/projects/{second}/revisions").status_code == 404
    assert _read_denials(tmp_path) == ["assistant:revisions"]


def test_overview_final_revalidation_emits_read_event(
    projects, bound_project_sessions, tmp_path, monkeypatch
):
    from kairos_web import assistant_api

    authority, _roots, (first, _) = projects
    view, _task = bound_project_sessions
    source = assistant_api._runtime_source

    def revoke_while_reading(*args, **kwargs):
        authority.revoke(view)
        return source(*args, **kwargs)

    monkeypatch.setattr(assistant_api, "_runtime_source", revoke_while_reading)
    client = TestClient(server.app)
    client.cookies.set(server.SESSION_COOKIE, server.SESSION_TOKEN)
    assert client.get(f"/api/assistant/projects/{first}/overview").status_code == 404
    assert _read_denials(tmp_path) == ["assistant:overview"]


def test_session_of_another_principal_emits_read_event(projects, bound_project_sessions, tmp_path):
    authority, roots, (first, _) = projects
    authority.grant(
        "web:other", first, REV, expires=int(time.time()) + 120, action="bind_runtime_project"
    )
    with closing(connect(tmp_path / "state.db")) as db:
        RuntimeRepository(db).create_session(
            RuntimeSession("foreign", "codex", str(roots[0]), "read_only"),
            "web",
            allowed_directories=(str(roots[0]),),
            project=authority.runtime_project("web:other", first, REV),
        )
    client = TestClient(server.app)
    client.cookies.set(server.SESSION_COOKIE, server.SESSION_TOKEN)
    assert client.get("/api/sessions/foreign/messages").status_code == 404
    assert _read_denials(tmp_path) == ["assistant:session"]
