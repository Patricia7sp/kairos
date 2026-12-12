"""Recusas de autenticação HTTP/WebSocket da Web gravam `auth.denied` sem vazar nada."""

from __future__ import annotations

import json
from pathlib import Path

import pytest
from starlette.testclient import TestClient
from starlette.websockets import WebSocketDisconnect

from kairos_security.events import (
    GLOBAL_DENIALS_PER_MINUTE,
    flush_suppressed,
    read_security_events,
)
from kairos_web import server

SESSION_ID = "conv-SEGREDO-7f3a9"
WRONG_TOKEN = "token-errado-ZXCV-1234"  # noqa: S105 - fixture sintética de teste
UNAUTHORIZED = {"error": "invalid_session_token"}


@pytest.fixture
def web(tmp_path, app_state_patcher):
    app_state_patcher.set(server.app.state, "kairos_home", tmp_path)
    client = TestClient(server.app)
    yield client, tmp_path
    client.close()


def auth_events(home: Path) -> list[dict]:
    result = read_security_events(home, limit=5000, codes=frozenset({"auth.denied"}))
    if result["state"] == "unavailable":
        return []
    assert result["state"] == "ready", result
    return result["events"]


def journal_text(home: Path) -> str:
    directory = home / "logs" / "security"
    if not directory.exists():
        return ""
    return "".join(path.read_text() for path in sorted(directory.glob("events-*.jsonl")))


def assert_no_leak(home: Path, *values: str) -> None:
    text = journal_text(home)
    for value in (server.SESSION_TOKEN, server.SESSION_TOKEN[:8], SESSION_ID, *values):
        assert value not in text


def test_missing_token_records_route_template_not_ids(web):
    client, home = web
    response = client.get(f"/api/sessions/{SESSION_ID}/messages")
    assert (response.status_code, response.json()) == (401, UNAUTHORIZED)
    (event,) = auth_events(home)
    assert event["reason"] == "session_token_missing"
    assert event["target_ref"] == "route:api.sessions.-session_id.messages"
    assert event["session_id"] is None
    assert_no_leak(home)


def test_invalid_token_and_cookie_never_reach_the_journal(web):
    client, home = web
    response = client.get("/api/sessions", headers={server.TOKEN_HEADER: WRONG_TOKEN})
    assert (response.status_code, response.json()) == (401, UNAUTHORIZED)
    client.cookies.set(server.SESSION_COOKIE, WRONG_TOKEN + "-cookie")
    assert client.get("/api/sessions").status_code == 401
    reasons = [event["reason"] for event in auth_events(home)]
    assert reasons == ["session_token_invalid", "session_token_invalid"]
    assert_no_leak(home, WRONG_TOKEN, WRONG_TOKEN[:8], server.TOKEN_HEADER, "cookie")


def test_unknown_api_path_is_recorded_without_the_raw_path(web):
    client, home = web
    assert client.get(f"/api/nada/{SESSION_ID}").status_code == 401
    (event,) = auth_events(home)
    assert event["target_ref"] == "route:unmatched"
    assert_no_leak(home)


def test_failed_login_is_recorded(web):
    client, home = web
    response = client.post("/api/auth/login", json={"token": WRONG_TOKEN})
    assert (response.status_code, response.json()) == (401, {"error": "invalid_token"})
    (event,) = auth_events(home)
    assert (event["reason"], event["target_ref"]) == (
        "login_token_invalid",
        "route:api.auth.login",
    )
    assert_no_leak(home, WRONG_TOKEN)


@pytest.mark.parametrize("route", ["/ws/chat", "/ws/runtime"])
def test_websocket_without_or_with_bad_credential_is_recorded(web, route):
    client, home = web
    for headers in ({}, {server.TOKEN_HEADER: WRONG_TOKEN}):
        with (
            pytest.raises(WebSocketDisconnect) as closed,
            client.websocket_connect(
                route + "?token=" + WRONG_TOKEN if headers else route, headers=headers
            ) as ws,
        ):
            ws.receive_text()
        assert closed.value.code == 4401
    events = list(reversed(auth_events(home)))  # o leitor devolve o mais novo primeiro
    assert [event["reason"] for event in events] == [
        "websocket_credential_missing",
        "websocket_credential_invalid",
    ]
    assert {event["target_ref"] for event in events} == {"route:" + route[1:].replace("/", ".")}
    assert_no_leak(home, WRONG_TOKEN)


def test_assistant_requires_the_browser_session(web):
    client, home = web
    response = client.get(
        "/api/assistant/projects", headers={server.TOKEN_HEADER: server.SESSION_TOKEN}
    )
    assert (response.status_code, response.json()) == (401, UNAUTHORIZED)
    (event,) = auth_events(home)
    assert (event["reason"], event["target_ref"]) == (
        "browser_session_required",
        "route:api.assistant.projects",
    )
    assert_no_leak(home)


def test_project_session_from_untrusted_origin_is_recorded(web, monkeypatch):
    client, home = web
    monkeypatch.setenv("KAIROS_ASSISTANT_ORIGIN", "https://kairos.example")
    client.cookies.set(server.SESSION_COOKIE, server.SESSION_TOKEN)
    response = client.post(
        "/api/runtime/sessions",
        json={"project_id": "12345678-1234-4123-8123-123456789abc", "revision": "a" * 40},
        headers={"Origin": "https://evil.example"},
    )
    assert (response.status_code, response.json()) == (403, {"error": "invalid_origin"})
    (event,) = auth_events(home)
    assert (event["reason"], event["target_ref"]) == (
        "origin_mismatch",
        "route:api.runtime.sessions",
    )
    assert_no_leak(home, "evil.example")


def test_burst_without_token_is_bounded_and_summarized(web):
    client, home = web
    for _ in range(500):
        assert client.get("/api/sessions").json() == UNAUTHORIZED
    written = auth_events(home)
    assert 0 < len(written) <= GLOBAL_DENIALS_PER_MINUTE
    flush_suppressed(home)
    summaries = read_security_events(
        home, limit=5000, codes=frozenset({"security_journal.suppressed"})
    )["events"]
    assert sum(item["count"] for item in summaries) == 500 - len(written)
    assert all(item["target_ref"] == "code:auth.denied" for item in summaries)


def test_public_routes_record_nothing(web):
    client, home = web
    assert client.get("/api/health").status_code == 200
    assert client.get("/api/auth/me").status_code == 200
    client.get("/")
    assert not (home / "logs" / "security").exists()


def test_authenticated_requests_record_nothing(web):
    client, home = web
    client.get("/api/auth/me", headers={server.TOKEN_HEADER: server.SESSION_TOKEN})
    assert not (home / "logs" / "security").exists()


def test_response_is_unchanged_when_the_journal_cannot_be_written(web):
    client, home = web
    (home / "logs").write_text("não é diretório")
    response = client.get("/api/sessions")
    assert (response.status_code, response.json()) == (401, UNAUTHORIZED)
    assert json.loads(response.content) == UNAUTHORIZED


def test_journal_write_runs_off_the_event_loop(web):
    import asyncio
    from unittest import mock

    from kairos_security import events

    real = events.emit_security_event
    loops = []

    def observe(*args, **kwargs):
        try:
            asyncio.get_running_loop()
            loops.append("no laço")
        except RuntimeError:
            loops.append("fora do laço")
        return real(*args, **kwargs)

    client, home = web
    with mock.patch.object(events, "emit_security_event", side_effect=observe):
        assert client.get("/api/sessions").status_code == 401
    assert loops == ["fora do laço"]
    assert len(auth_events(home)) == 1


# -- revisão: orçamento, falhas, cobertura e mutações ------------------------------


def test_spread_flood_is_capped_per_reason_not_per_route(web):
    client, home = web
    routes = [
        "/api/sessions",
        "/api/sessions/a",
        "/api/sessions/a/messages",
        "/api/config",
        "/api/assistant/projects",
    ]
    for _ in range(70):
        for route in routes:
            assert client.get(route).status_code == 401
    written = auth_events(home)
    assert len({event["target_ref"] for event in written}) > 1
    assert len(written) <= GLOBAL_DENIALS_PER_MINUTE


def test_auth_flood_exhausts_only_its_own_budget(tmp_path):
    from datetime import UTC, datetime, timedelta

    from kairos_observability.security_journal import RetentionPolicy
    from kairos_security.events import emit_security_event

    policy = RetentionPolicy(max_bytes=64 * 1024)
    start = datetime(2026, 12, 1, tzinfo=UTC)
    statuses = []
    for minute in range(120):
        for reason in ("session_token_missing", "session_token_invalid"):
            moment = start + timedelta(minutes=minute)
            statuses.append(
                emit_security_event(
                    "auth.denied",
                    result="denied",
                    reason=reason,
                    target_ref=f"route:api.r{minute}",
                    home=tmp_path,
                    clock=lambda moment=moment: moment,
                    policy=policy,
                )
            )
    assert any(item.detail == "anonymous_budget" for item in statuses)
    later = start + timedelta(hours=3)
    other = emit_security_event(
        "assistant.project_denied",
        result="denied",
        reason="read_refused",
        target_ref="assistant:session",
        home=tmp_path,
        clock=lambda: later,
        policy=policy,
    )
    assert other.status == "written"


def test_failure_inside_the_recorder_keeps_the_same_401_and_4401(web, monkeypatch, caplog):
    from kairos_web import auth_events

    client, _ = web

    def broken(*args, **kwargs):
        raise RuntimeError(server.SESSION_TOKEN)

    for target in ("route_ref", "_emit"):
        with monkeypatch.context() as patch:
            patch.setattr(auth_events, target, broken)
            response = client.get(
                f"/api/sessions/{SESSION_ID}", headers={server.TOKEN_HEADER: WRONG_TOKEN}
            )
            assert (response.status_code, response.json()) == (401, UNAUTHORIZED)
            with (
                pytest.raises(WebSocketDisconnect) as closed,
                client.websocket_connect("/ws/chat") as ws,
            ):
                ws.receive_text()
            assert closed.value.code == 4401
    assert "auth_denied_record_failed" in caplog.text
    for value in (server.SESSION_TOKEN, WRONG_TOKEN, SESSION_ID):
        assert value not in caplog.text


def test_protected_chat_path_without_token_is_recorded_in_the_app_home(web):
    client, home = web
    response = client.post(
        "/api/chat/sessions/protected_x/tool-approvals/a", json={"decision": "allow"}
    )
    assert response.status_code == 401
    events = read_security_events(home, codes=frozenset({"protected_chat.ingress_denied"}))
    assert [event["reason"] for event in events["events"]] == ["session_cookie_invalid"]


def test_unknown_share_token_is_recorded_without_the_token(web):
    client, home = web
    guess = "adivinhado-" + "Q" * 20
    assert client.get(f"/shared/{guess}").status_code == 404
    (event,) = auth_events(home)
    assert (event["reason"], event["target_ref"]) == (
        "share_token_unknown",
        "route:shared.-share_token",
    )
    assert_no_leak(home, guess)


def test_preflight_without_credential_records_nothing(web):
    client, home = web
    response = client.options("/api/config")
    assert response.status_code == 401
    assert auth_events(home) == []


def test_failed_login_keeps_the_serial_attempt_pause(web):
    import time

    client, _ = web
    started = time.monotonic()
    assert client.post("/api/auth/login", json={"token": WRONG_TOKEN}).status_code == 401
    assert time.monotonic() - started >= 0.35


def test_bound_creation_without_browser_cookie_is_recorded(web):
    client, home = web
    response = client.post(
        "/api/runtime/sessions",
        json={"project_id": "12345678-1234-4123-8123-123456789abc", "revision": "a" * 40},
        headers={server.TOKEN_HEADER: server.SESSION_TOKEN},
    )
    assert (response.status_code, response.json()) == (401, UNAUTHORIZED)
    (event,) = auth_events(home)
    assert (event["reason"], event["target_ref"]) == (
        "browser_session_required",
        "route:api.runtime.sessions",
    )


def test_method_mismatch_still_records_the_route_template(web):
    client, home = web
    assert client.delete("/api/config").status_code == 401
    (event,) = auth_events(home)
    assert event["target_ref"] == "route:api.config"


def test_route_reference_is_sanitized_and_bounded():
    from starlette.applications import Starlette
    from starlette.routing import Route

    from kairos_web.auth_events import route_ref

    async def endpoint(request):
        return None

    long_segment = "segmento" * 12
    app = Starlette(
        routes=[
            Route("/api/a b+c/{item_id:int}/x", endpoint),
            Route(f"/api/{long_segment}", endpoint),
        ]
    )

    def scope(path):
        return {"type": "http", "path": path, "method": "GET", "root_path": "", "headers": []}

    assert route_ref(app, scope("/api/a b+c/7/x")) == "route:api.a_b_c.-item_id.x"
    bounded = route_ref(app, scope(f"/api/{long_segment}"))
    assert bounded.startswith("route:api.segmento")
    assert len(bounded) == len("route:") + 64
