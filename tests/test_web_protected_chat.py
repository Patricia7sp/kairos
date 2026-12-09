import asyncio
import json
import socket
import sqlite3
import time
from contextlib import closing

import httpx
import pytest
from starlette.testclient import TestClient
from starlette.websockets import WebSocketDisconnect
from test_chat_search_loop import RoundGateway, make_service
from test_chat_tool_approval import mutator_round
from uvicorn import Config, Server

from kairos_cli.handlers import cmd_web
from kairos_integration.protected_chat import ProtectedBinding, ProtectedChatFlow
from kairos_integration.turn_ownership import SQLiteAsyncTurnLeaseBackend
from kairos_providers import (
    CanonicalToolCall,
    ProviderError,
    ProviderErrorKind,
    ProviderEvent,
    ProviderModelRef,
)
from kairos_state.connection import initialize_schema
from kairos_state.repositories import SessionRepository
from kairos_state.repositories.chat_approvals import ChatApprovalLedger
from kairos_tools.protected_chat_create import TEMPLATE, ProtectedChatCreate
from kairos_web import server
from kairos_web.protected_chat import SUBPROTOCOL, ProtectedChatWeb

ORIGIN = "https://example.test"
SESSION = "protected_" + "a" * 32
OTHER = "protected_" + "b" * 32
SENTINEL = "PRIVATE_PROVIDER_SENTINEL"
FILE = "notes.txt"
CATALOG_TEXT = TEMPLATE.decode()
PROXY_IP = "172.23.0.2"


def round_for(*, content=CATALOG_TEXT, name="write_file", extra=()):
    return [
        ProviderEvent(kind="text_delta", text=SENTINEL),
        ProviderEvent(kind="reasoning_delta", reasoning=SENTINEL),
        *mutator_round(
            CanonicalToolCall(SENTINEL, name, json.dumps({"path": FILE, "content": content})),
            *extra,
        ),
    ]


@pytest.fixture
def site(tmp_path, monkeypatch):
    database = tmp_path / "state.db"
    with closing(sqlite3.connect(database, check_same_thread=False)) as db:
        db.row_factory = sqlite3.Row
        initialize_schema(db)
        SessionRepository(db).ensure(SESSION, "web")
        db.commit()
        ledger = ChatApprovalLedger(database)
        ledger.initialize()
        writer = ProtectedChatCreate(ledger, b"internal testing key" * 2)
        root = tmp_path / "private"
        root.mkdir(mode=0o700)
        target = writer.register(SESSION, root, FILE, expires_at=time.time() + 300)
        flow = ProtectedChatFlow(
            writer,
            {
                SESSION: ProtectedBinding(
                    "Projeto", "Workspace", target, ProviderModelRef("openrouter", "test/model")
                )
            },
        )
        monkeypatch.setattr(
            server.app.state, "protected_chat", ProtectedChatWeb(ORIGIN, flow), raising=False
        )
        client = TestClient(server.app, base_url=ORIGIN)
        client.cookies.set(server.SESSION_COOKIE, server.SESSION_TOKEN)
        client.headers["Origin"] = ORIGIN

        def configure(rounds, **kwargs):
            gateway = RoundGateway(rounds)
            service = make_service(
                db, gateway, turn_leases=SQLiteAsyncTurnLeaseBackend(database), **kwargs
            )
            monkeypatch.setattr(server.app.state, "interaction_service", service, raising=False)
            return gateway

        yield client, root / FILE, configure, db


def _ws(client, **kwargs):
    return client.websocket_connect(
        "wss://example.test/ws/chat", subprotocols=[SUBPROTOCOL], **kwargs
    )


def _message(ws, *, session=SESSION):
    ws.send_json(
        {"type": "message", "session_id": session, "content": "Crie as anotações.", "tools": True}
    )


def _receive_until(ws, kind):
    frames = []
    for _ in range(12):
        frames.append(ws.receive_json())
        if frames[-1]["type"] == kind:
            return frames
        assert frames[-1]["type"] not in {"turn_end", "turn_error"}, frames
    pytest.fail(f"evento {kind} não chegou")


def _path(approval, session=SESSION):
    return f"/api/chat/sessions/{session}/tool-approvals/{approval}"


def _dashboard_config(monkeypatch, proxy):
    from types import SimpleNamespace

    monkeypatch.setenv("KAIROS_WEB_PROTECTED_PROXY_IP", proxy)
    monkeypatch.setenv("FORWARDED_ALLOW_IPS", "127.0.0.1")
    calls = []
    monkeypatch.setattr("uvicorn.run", lambda app, **options: calls.append(Config(app, **options)))
    code = cmd_web(SimpleNamespace(host="127.0.0.1", port=9119, no_browser=True))
    return code, calls


def _proxied_dashboard(monkeypatch, client_ip, proxy=PROXY_IP):
    code, calls = _dashboard_config(monkeypatch, proxy)
    assert code == 0
    (config,) = calls
    config.load()
    client = TestClient(
        config.loaded_app, base_url="http://example.test", client=(client_ip, 12000)
    )
    client.cookies.set(server.SESSION_COOKIE, server.SESSION_TOKEN)
    return client


def test_dashboard_atesta_https_e_wss_so_pelo_proxy(site, monkeypatch):
    _, target, configure, _ = site
    configure([round_for()])
    client = _proxied_dashboard(monkeypatch, PROXY_IP)
    headers = {"Origin": ORIGIN, "X-Forwarded-Proto": "https", "X-Forwarded-For": "100.80.0.1"}
    with client.websocket_connect("/ws/chat", subprotocols=[SUBPROTOCOL], headers=headers) as ws:
        _message(ws)
        request = _receive_until(ws, "tool_approval_request")[-1]
        path = _path(request["approval_id"])
        assert client.post(path + "/status", json={}, headers=headers).json()["state"] == "pending"
        assert not target.exists()
        assert client.post(path, json={"decision": "allow"}, headers=headers).status_code == 200
        _receive_until(ws, "turn_end")
    assert target.read_bytes() == TEMPLATE


@pytest.mark.parametrize(
    ("client_ip", "proto_headers"),
    [
        ("172.23.0.3", [("X-Forwarded-Proto", "https"), ("X-Forwarded-For", PROXY_IP)]),
        ("127.0.0.1", [("X-Forwarded-Proto", "https"), ("X-Forwarded-For", PROXY_IP)]),
        (PROXY_IP, []),
        (PROXY_IP, [("Forwarded", "proto=https")]),
        (PROXY_IP, [("X-Forwarded-Proto", "https"), ("X-Forwarded-Proto", "https")]),
        (PROXY_IP, [("X-Forwarded-Proto", "https,http")]),
        (PROXY_IP, [("X-Forwarded-Proto", "wss")]),
    ],
)
def test_dashboard_recusa_evidencia_de_transporte_invalida(
    site, monkeypatch, client_ip, proto_headers
):
    client = _proxied_dashboard(monkeypatch, client_ip)
    headers = httpx.Headers([("Origin", ORIGIN), *proto_headers])
    path = _path("a" * 32)
    assert client.post(path + "/status", json={}, headers=headers).status_code == 403
    assert client.post(path, json={"decision": "allow"}, headers=headers).status_code == 403
    with (
        pytest.raises(WebSocketDisconnect),
        client.websocket_connect("/ws/chat", subprotocols=[SUBPROTOCOL], headers=headers),
    ):
        pytest.fail("ingresso protegido não pode negociar transporte sem evidência")


@pytest.mark.parametrize(
    "proxy",
    [
        "*",
        "127.0.0.1",
        "172.23.0.0/24",
        "8.8.8.8",
        "192.0.2.9",
        "172.15.255.254",
        "172.32.0.1",
        "172.23.0.2,172.23.0.3",
    ],
)
def test_dashboard_recusa_proxy_amplo_ou_invalido(monkeypatch, proxy):
    code, calls = _dashboard_config(monkeypatch, proxy)
    assert code != 0
    assert not calls


@pytest.mark.parametrize("proxy", ["10.8.0.2", "172.16.0.2", "172.31.0.2", "192.168.3.2"])
def test_dashboard_aceita_ipv4_nas_faixas_privadas(monkeypatch, proxy):
    code, calls = _dashboard_config(monkeypatch, proxy)
    assert code == 0
    assert len(calls) == 1


def test_dashboard_preserva_headers_do_proxy_para_login_legado(site, monkeypatch):
    monkeypatch.delenv("KAIROS_WEB_HTTP_COOKIE_HOST", raising=False)
    client = _proxied_dashboard(monkeypatch, "127.0.0.1", proxy="")
    headers = {"Origin": ORIGIN, "X-Forwarded-Proto": "https"}
    login = client.post("/api/auth/login", json={"token": server.SESSION_TOKEN}, headers=headers)
    assert login.status_code == 200
    assert "Secure" in login.headers["set-cookie"]
    assert client.post(_path("a" * 32) + "/status", json={}, headers=headers).status_code == 403


def test_dashboard_registra_cliente_encaminhado_no_log_uvicorn(monkeypatch, capsys):
    code, calls = _dashboard_config(monkeypatch, proxy="")
    assert code == 0
    (config,) = calls
    config.http = "h11"
    config.lifespan = "off"
    forwarded_ip = "198.51.100.7"

    async def request(listener):
        uvicorn_server = Server(config)
        task = asyncio.create_task(uvicorn_server.serve(sockets=[listener]))
        try:
            async with asyncio.timeout(5):
                while not uvicorn_server.started:
                    if task.done():
                        await task
                        pytest.fail("Uvicorn encerrou antes de aceitar conexões")
                    await asyncio.sleep(0.01)
            port = listener.getsockname()[1]
            async with httpx.AsyncClient(trust_env=False, timeout=5) as client:
                response = await client.get(
                    f"http://127.0.0.1:{port}/api/health",
                    headers={"X-Forwarded-For": forwarded_ip},
                )
            assert response.status_code == 200
        finally:
            uvicorn_server.should_exit = True
            await asyncio.wait_for(task, timeout=5)

    with socket.socket() as listener:
        listener.bind(("127.0.0.1", 0))
        asyncio.run(request(listener))

    (access,) = [line for line in capsys.readouterr().out.splitlines() if "GET /api/health" in line]
    assert f"{forwarded_ip}:" in access


def test_wss_aprovacao_real_sem_eco_no_turno_seguinte(site, caplog):
    client, target, configure, db = site

    class NoHooks:
        def for_turn(self):
            pytest.fail("observadores do stream não devem receber o turno protegido")

        async def emit(self, *_args, **_kwargs):
            pytest.fail("hooks legados não devem receber o turno protegido")

    gateway = configure(
        [round_for(), round_for(content=SENTINEL)], hooks=NoHooks(), stream_hooks=NoHooks()
    )
    with _ws(client) as ws:
        assert ws.accepted_subprotocol == SUBPROTOCOL
        _message(ws)
        frames = _receive_until(ws, "tool_approval_request")
        approval = frames[-1]
        summary = approval["approval_summary"]
        assert summary["destination"] == FILE and summary["content"].encode() == TEMPLATE
        assert approval["tool_call"]["arguments"] == "{}" and not target.exists()
        path = _path(approval["approval_id"])
        assert client.post(path + "/status", json={}).json()["state"] == "pending"
        assert client.post(path, json={"decision": "allow"}).json() == {"status": "decided"}
        assert client.post(path, json={"decision": "allow"}).status_code == 409
        frames += _receive_until(ws, "turn_end")
        assert target.read_bytes() == TEMPLATE and len(gateway.requests) == 1
        assert client.post(path + "/status", json={}).json()["state"] == "succeeded"
        _message(ws)
        rejected = _receive_until(ws, "turn_end")
        assert {event["type"] for event in rejected} == {"turn_start", "delta", "turn_end"}
    assert len(gateway.requests) == 2
    assert all(not message.tool_calls for message in gateway.requests[1].messages)
    assert SENTINEL not in repr(gateway.requests[1]) + json.dumps(frames + rejected) + caplog.text
    assert SENTINEL not in "\n".join(db.iterdump())


def test_wss_responde_texto_sem_concessao_e_continua_recusando_escrita(site):
    client, target, configure, db = site
    server.app.state.protected_chat.flow.ledger.revoke(SESSION)
    gateway = configure(
        [
            [
                ProviderEvent(kind="text_delta", text="Olá!"),
                ProviderEvent(kind="reasoning_delta", reasoning=SENTINEL),
                ProviderEvent(kind="finish", finish_reason="stop"),
            ]
        ]
    )
    with _ws(client) as ws:
        ws.send_json({"type": "message", "session_id": SESSION, "content": "Olá", "tools": False})
        reply = _receive_until(ws, "turn_end")
        assert [frame["type"] for frame in reply] == ["turn_start", "delta", "turn_end"]
        assert reply[1]["text"] == "Olá!"
        _message(ws)
        assert _receive_until(ws, "turn_error")[-1]["error_kind"] == "approval_not_found"
    (request,) = gateway.requests
    assert request.model == ProviderModelRef("openrouter", "test/model")
    assert request.tools == ()
    (message,) = request.messages
    assert message.role == "user" and message.content[0].value == "Olá"
    assert SENTINEL not in repr(reply) + "\n".join(db.iterdump())
    assert not target.exists()


def test_wss_texto_recusa_ferramenta_inesperada_sem_eco(site):
    client, target, configure, db = site
    gateway = configure([round_for()])
    with _ws(client) as ws:
        ws.send_json({"type": "message", "session_id": SESSION, "content": "Olá", "tools": False})
        frames = _receive_until(ws, "turn_error")
    assert [frame["type"] for frame in frames] == ["turn_start", "turn_error"]
    assert frames[-1]["error_kind"] == "provider_incompatible"
    assert SENTINEL not in repr(frames) + "\n".join(db.iterdump())
    assert len(gateway.requests) == 1 and not target.exists()


@pytest.mark.parametrize("kind", [ProviderErrorKind.POLICY, ProviderErrorKind.RATE_LIMIT])
def test_wss_texto_informa_motivo_sanitizado_do_provedor(site, kind):
    client, target, configure, _ = site
    configure([[ProviderError(kind, SENTINEL, retryable=True)]])
    with _ws(client) as ws:
        ws.send_json({"type": "message", "session_id": SESSION, "content": "Olá", "tools": False})
        frames = _receive_until(ws, "turn_error")
    assert frames[-1]["error_kind"] == f"provider_{kind}"
    assert SENTINEL not in repr(frames)
    assert not target.exists()


def test_disconnect_cerca_pedido_pendente_e_reconnect_so_consulta(site):
    client, target, configure, db = site
    gateway = configure([round_for(), round_for(content=SENTINEL)])
    with _ws(client) as ws:
        ws.send_json(
            {"type": "message", "session_id": SESSION, "content": "ORPHAN_FIRST", "tools": True}
        )
        request = _receive_until(ws, "tool_approval_request")[-1]["approval_id"]
    path = _path(request)
    with _ws(client):
        assert client.post(path + "/status", json={}).json()["state"] == "interrupted_not_executed"
        assert client.post(path, json={"decision": "allow"}).status_code == 404
    assert not target.exists() and len(gateway.requests) == 1
    with _ws(client) as ws:
        _message(ws)
        _receive_until(ws, "turn_end")
    assert len(gateway.requests) == 2
    assert "ORPHAN_FIRST" not in repr(gateway.requests[1]) + "\n".join(db.iterdump())


@pytest.mark.parametrize(
    "field,value",
    [
        ("provider", "elsewhere"),
        ("model", "unbound"),
        ("profile", "other"),
        ("activity", "search"),
        ("parameters", {"routing": {}}),
    ],
)
def test_wss_recusa_overrides_da_selecao_protegida(site, field, value):
    client, target, configure, _ = site
    gateway = configure([round_for()])
    with _ws(client) as ws:
        ws.send_json(
            {
                "type": "message",
                "session_id": SESSION,
                "content": "Tente",
                "tools": True,
                field: value,
            }
        )
        assert ws.receive()["type"] == "websocket.close"
    assert gateway.requests == [] and not target.exists()


def test_wss_encerra_upgrade_aceito_quando_conversa_nao_tem_vinculo(site):
    _, target, configure, _ = site
    gateway = configure([round_for()])
    inbound = iter(
        [
            {"type": "websocket.connect"},
            {
                "type": "websocket.receive",
                "text": json.dumps(
                    {"type": "message", "session_id": OTHER, "content": "Tente", "tools": True}
                ),
            },
        ]
    )
    outbound = []

    async def receive():
        return next(inbound)

    async def send(frame):
        outbound.append(frame)

    scope = {
        "type": "websocket",
        "scheme": "wss",
        "path": "/ws/chat",
        "query_string": b"",
        "subprotocols": [SUBPROTOCOL],
        "headers": [
            (b"origin", ORIGIN.encode()),
            (b"cookie", f"{server.SESSION_COOKIE}={server.SESSION_TOKEN}".encode()),
        ],
    }
    asyncio.run(server.app(scope, receive, send))
    assert [frame["type"] for frame in outbound] == ["websocket.accept", "websocket.close"]
    assert outbound[-1]["code"] == 1008
    assert gateway.requests == [] and not target.exists()


def test_namespace_nao_abre_api_de_sessao_legada(site):
    client, _, configure, db = site
    configure([])
    legacy = f"/api/sessions/{SESSION}"
    for method, suffix, options in (
        ("GET", "", {}),
        ("GET", "/messages", {}),
        ("PATCH", "", {"json": {"archived": True}}),
        ("DELETE", "", {}),
        ("GET", "/shares", {}),
        ("POST", "/shares", {"json": {}}),
        ("DELETE", "/shares/1", {}),
    ):
        response = client.request(method, legacy + suffix, **options)
        assert response.status_code == 404 and response.json() == {"error": "session_not_found"}
    assert SessionRepository(db).get(SESSION)["archived"] == 0


def test_reconcessao_nao_rearma_conexao_ja_usada(site):
    client, target, configure, _ = site
    gateway = configure([round_for(content=SENTINEL), round_for()])
    authority = server.app.state.protected_chat.flow
    binding = authority.binding(SESSION)
    with _ws(client) as ws:
        _message(ws)
        _receive_until(ws, "turn_end")
        authority.ledger.revoke(SESSION)
        authority.writer.register(SESSION, binding.target.root, FILE, expires_at=time.time() + 300)
        _message(ws)
        assert _receive_until(ws, "turn_error")[-1]["error_kind"] == "approval_not_found"
    assert len(gateway.requests) == 1 and not target.exists()


def test_erro_bruto_do_provider_nao_vira_evento_log_nem_transcript(site, caplog):
    client, target, configure, db = site
    configure([[ProviderEvent(kind="text_delta", text=SENTINEL), RuntimeError(SENTINEL)]])
    with _ws(client) as ws:
        _message(ws)
        frames = _receive_until(ws, "turn_error")
    assert [frame["type"] for frame in frames] == ["turn_start", "turn_error"]
    assert frames[-1]["error_kind"] == "protected_unavailable"
    assert SENTINEL not in repr(frames) + caplog.text + "\n".join(db.iterdump())
    assert not target.exists()


def test_sem_composicao_protegida_falha_fechado(site, monkeypatch):
    client, target, configure, _ = site
    gateway = configure([round_for()])
    monkeypatch.delattr(server.app.state, "protected_chat")
    with pytest.raises(WebSocketDisconnect), _ws(client):
        pytest.fail("modo protegido indisponível")
    assert client.post(_path("c" * 32), json={"decision": "allow"}).status_code == 503
    assert gateway.requests == [] and not target.exists()


def test_matriz_http_wss_recusa_origem_header_ticket_e_escopo(site):
    client, target, configure, _ = site
    configure([round_for()])
    with pytest.raises(WebSocketDisconnect), _ws(client, headers={"Origin": "https://wrong.test"}):
        pytest.fail("origem errada")
    with client.websocket_connect(
        "wss://example.test/ws/chat", headers={server.TOKEN_HEADER: server.SESSION_TOKEN}
    ) as legacy:
        _message(legacy)
        assert legacy.receive()["code"] == 1008
    with _ws(client) as ws:
        _message(ws)
        request = _receive_until(ws, "tool_approval_request")[-1]["approval_id"]
        path = _path(request)
        for suffix, body in (("", {"decision": "allow"}), ("/status", {})):
            endpoint = path + suffix
            hidden = client.post(_path(request, OTHER) + suffix, json=body)
            invented = client.post(_path("c" * 32) + suffix, json=body)
            assert (
                hidden.status_code == invented.status_code == 404
                and hidden.json() == invented.json()
            )
            assert (
                client.post(
                    endpoint, json=body, headers={server.TOKEN_HEADER: server.SESSION_TOKEN}
                ).status_code
                == 403
            )
            assert (
                client.post(
                    endpoint, json=body, headers={"Origin": "https://wrong.test"}
                ).status_code
                == 403
            )
            assert client.post(endpoint + "?token=unused", json=body).status_code == 403
            assert client.post(endpoint, json=body, headers={"Cookie": ""}).status_code == 401
        assert (
            client.post(
                path,
                content='{"decision":"deny","decision":"allow"}',
                headers={"Content-Type": "application/json"},
            ).status_code
            == 400
        )
        assert client.post(path, json={"decision": "deny"}).status_code == 200
        frames = _receive_until(ws, "turn_end")
        assert any(
            json.loads(event["tool_result"]["content"])["status"] == "denied"
            for event in frames
            if event["type"] == "tool_result"
        )
    assert not target.exists()
