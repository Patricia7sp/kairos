import asyncio
import time
from contextlib import closing

import pytest
from fastapi.testclient import TestClient
from runtime_support import capabilities
from starlette.websockets import WebSocketDisconnect
from test_assistant_authority import OPERATOR
from test_audit_target_authority import REV
from test_runtime_service import FakeRuntime

from kairos_integration.task_contract import RuntimeTaskGrant, RuntimeTaskRequest
from kairos_runtime import RuntimeEvent, RuntimeSession
from kairos_runtime.service import AgentRuntimeService
from kairos_runtime.store import RuntimeStore
from kairos_state import connect, migrate
from kairos_state.repositories.runtime import RuntimeRepository
from kairos_web import server

pytest_plugins = ("test_assistant_authority",)


@pytest.fixture
def bound_project_sessions(projects, tmp_path, monkeypatch):
    authority, roots, (first, second) = projects
    expires = int(time.time()) + 120
    view = authority.grant(OPERATOR, first, REV, expires=expires, action="view_assistant_project")
    monkeypatch.setattr(server.app.state, "kairos_home", tmp_path, raising=False)
    monkeypatch.setattr(server.app.state, "assistant_authority", authority, raising=False)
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
    projects, bound_project_sessions, monkeypatch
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
    assert client.get("/api/sessions/two").status_code == 404
    assert client.get("/api/sessions", params={"q": "conteúdo interno"}).json()["total"] == 2
    assert client.post("/api/sessions/one/shares", json={}).status_code == 404

    class Runtime:
        async def subscribe(self, session_id, _cursor):
            yield RuntimeEvent(1, "first", session_id, task.turn_id, 1, "v1:one:1", "text", {})
            authority.revoke(view)
            yield RuntimeEvent(1, "second", session_id, task.turn_id, 2, "v1:one:2", "text", {})

    monkeypatch.setattr(server.app.state, "runtime_client", Runtime(), raising=False)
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


def test_revoked_view_still_allows_owner_to_stop_active_runtime(
    projects, bound_project_sessions, tmp_path, monkeypatch
):
    authority, roots, (_, project) = projects
    _, other_task = bound_project_sessions
    view = authority.grant(
        OPERATOR, project, REV, expires=int(time.time()) + 120, action="view_assistant_project"
    )
    origin = "https://kairos.test"
    monkeypatch.setenv("KAIROS_ASSISTANT_ORIGIN", origin)

    class Runtime(FakeRuntime):
        async def cancel_turn(self, session, external_turn_id):
            await self.events.put({"kind": "turn", "payload": {"state": "cancelled"}})

    store = RuntimeStore(tmp_path / "state.db")
    service = AgentRuntimeService(store, Runtime(), allowed_directories=tuple(map(str, roots)))
    monkeypatch.setattr(server.app.state, "runtime_client", service, raising=False)

    async def start():
        async with asyncio.timeout(5):
            turn_id = await service.submit("two", "conteúdo interno", "first")
            while (await store.get_turn(turn_id))["state"] != "running":
                await asyncio.sleep(0.01)
        return turn_id

    with TestClient(server.app) as client:
        try:
            turn = client.portal.call(start)
            authority.revoke(view)
            control = "/api/runtime/sessions/two"
            payload = {"turn_id": turn}
            trusted = {"origin": origin}
            assert client.post(f"{control}/cancel", json=payload).status_code == 401
            header_only = {**trusted, server.TOKEN_HEADER: server.SESSION_TOKEN}
            assert (
                client.post(f"{control}/cancel", headers=header_only, json=payload).status_code
                == 404
            )
            client.cookies.set(server.SESSION_COOKIE, server.SESSION_TOKEN)
            assert client.get("/api/sessions/two/messages").status_code == 404
            assert client.post(f"{control}/cancel", json=payload).status_code == 403
            assert client.post(f"{control}/end").status_code == 403
            wrong_turn = client.post(
                f"{control}/cancel", headers=trusted, json={"turn_id": other_task.turn_id}
            )
            assert wrong_turn.status_code == 422
            response = client.post(f"{control}/cancel", headers=trusted, json=payload)
            assert response.status_code == 200
            assert client.portal.call(store.get_turn, turn)["state"] == "cancelled"
            end = client.post(f"{control}/end", headers=trusted)
            assert end.status_code == 200
            assert client.portal.call(service.get, "two")["state"] == "ended"
            assert client.get("/api/sessions/two").status_code == 404
        finally:
            client.portal.call(service.aclose)


def test_scoped_runtime_creation_passes_only_authorized_selectors(projects, monkeypatch):
    authority, _, (project, _) = projects
    expires = int(time.time()) + 120
    grant = authority.grant(OPERATOR, project, REV, expires=expires, action="bind_runtime_project")
    calls = []

    class Runtime:
        async def create_project(self, project_id, revision, grant_ref, session_id=None):
            calls.append((project_id, revision, grant_ref, session_id))
            return {"session_id": "scoped", "sandbox_profile": "read_only"}

    monkeypatch.setattr(server.app.state, "assistant_authority", authority, raising=False)
    monkeypatch.setattr(server.app.state, "runtime_client", Runtime(), raising=False)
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
    assert grant not in accepted.text and calls == [(project, REV, grant, None)]
    authority.revoke(grant)
    assert client.post("/api/runtime/sessions", headers=headers, json=payload).status_code == 404
    assert len(calls) == 1
