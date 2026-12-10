import time
from contextlib import closing

from fastapi.testclient import TestClient
from runtime_support import capabilities
from test_assistant_authority import OPERATOR
from test_audit_target_authority import REV

from kairos_runtime import RuntimeSession
from kairos_state import connect, migrate
from kairos_state.repositories.runtime import RuntimeRepository
from kairos_web import server

pytest_plugins = ("test_assistant_authority",)


def test_overview_reads_only_bound_project_and_revalidates_grant(projects, tmp_path, monkeypatch):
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
            repo.admit(name, "first", "conteúdo interno")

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
    assert "conteúdo interno" not in response.text and str(roots[0]) not in response.text
    assert body["sources"]["audit"]["reason"] == "source_not_integrated"
    inaccessible = client.get(f"/api/assistant/projects/{second}/overview")
    assert inaccessible.status_code == 404
    authority.revoke(view)
    denied = client.get(offer)
    assert denied.status_code == 404 and denied.json() == inaccessible.json()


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
