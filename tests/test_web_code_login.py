"""Login por código no servidor real: do pedido à sessão encerrada."""

from __future__ import annotations

import re
import sqlite3
import time

import pytest
from starlette.testclient import TestClient
from starlette.websockets import WebSocketDisconnect

from kairos_gateway.service import SendResult
from kairos_security.web_identity import IdentityStore
from kairos_web import identity_api, server

EMAIL = "ana@exemplo.org"


class Mailbox:
    def __init__(self):
        self.sent = []

    def send(self, target, payload):
        self.sent.append((target, payload))
        return SendResult(ok=True)

    @property
    def code(self):
        return re.search(r"\b\d{6}\b", self.sent[-1][1])[0]


@pytest.fixture
def mailbox(monkeypatch):
    box = Mailbox()
    monkeypatch.setattr(identity_api, "_email_adapter", lambda _home: box)
    return box


@pytest.fixture
def store(tmp_path, app_state_patcher):
    app_state_patcher.set(server.app.state, "kairos_home", tmp_path)
    store = IdentityStore(tmp_path)
    store.create_user(EMAIL, "Ana", "owner")
    return store


@pytest.fixture
def client(store, mailbox):
    client = TestClient(server.app)
    yield client
    client.close()


def sign_in(client, mailbox):
    challenge = client.post("/api/auth/code", json={"email": EMAIL}).json()["challenge"]
    response = client.post("/api/auth/verify", json={"challenge": challenge, "code": mailbox.code})
    assert response.status_code == 200, response.text
    return response


def test_codigo_recebido_abre_uma_sessao_que_vale_nas_rotas_protegidas(client, mailbox):
    assert client.get("/api/auth/sessions").status_code == 401
    response = sign_in(client, mailbox)
    cookie = response.headers["set-cookie"]
    assert "HttpOnly" in cookie
    assert "SameSite=lax" in cookie
    assert "Max-Age=2592000" in cookie
    assert server.SESSION_TOKEN not in cookie
    assert mailbox.sent[0][0] == f"email:{EMAIL}"
    assert client.get("/api/auth/me").json()["authenticated"] is True
    (session,) = client.get("/api/auth/sessions").json()["sessions"]
    assert session["current"] is True


def test_assistente_aceita_a_sessao_por_codigo(client, mailbox):
    denied = client.get("/api/assistant/projects").status_code
    sign_in(client, mailbox)
    assert denied == 401
    assert client.get("/api/assistant/projects").status_code != 401


def test_email_desconhecido_recebe_a_mesma_resposta_e_nenhum_envio(client, mailbox):
    known = client.post("/api/auth/code", json={"email": EMAIL})
    unknown = client.post("/api/auth/code", json={"email": "bia@exemplo.org"})
    assert (known.status_code, known.json().keys()) == (unknown.status_code, unknown.json().keys())
    assert len(mailbox.sent) == 1


def test_codigo_errado_e_registrado_sem_vazar_o_valor(client, mailbox, tmp_path):
    challenge = client.post("/api/auth/code", json={"email": EMAIL}).json()["challenge"]
    wrong = "000000" if mailbox.code != "000000" else "111111"
    response = client.post("/api/auth/verify", json={"challenge": challenge, "code": wrong})
    assert (response.status_code, response.json()) == (401, {"error": "invalid_code"})
    assert "set-cookie" not in response.headers
    journal = "".join(p.read_text() for p in (tmp_path / "logs" / "security").glob("*.jsonl"))
    assert "login_code_invalid" in journal
    for secret in (wrong, mailbox.code, challenge, EMAIL):
        assert secret not in journal


def test_pedido_repetido_diz_quanto_esperar(client, mailbox):
    client.post("/api/auth/code", json={"email": EMAIL})
    response = client.post("/api/auth/code", json={"email": EMAIL})
    assert response.status_code == 429
    assert 0 < response.json()["retry_after"] <= 60
    assert len(mailbox.sent) == 1


@pytest.mark.parametrize("missing", ["user", "channel"])
def test_sem_pessoa_ou_sem_canal_so_o_token_e_oferecido(client, store, monkeypatch, missing):
    assert client.get("/api/auth/me").json()["code_login"] is True
    if missing == "user":
        store.deactivate_user(store.active_user().id)
    else:
        monkeypatch.setattr(identity_api, "_email_adapter", lambda _home: None)
    assert client.get("/api/auth/me").json()["code_login"] is False
    assert client.post("/api/auth/code", json={"email": EMAIL}).status_code == 503
    login = client.post("/api/auth/login", json={"token": server.SESSION_TOKEN})
    assert login.status_code == 200
    assert client.get("/api/auth/me").json()["authenticated"] is True


def test_falha_no_envio_vai_ao_log_sem_destino_nem_codigo(client, mailbox, monkeypatch, caplog):
    monkeypatch.setattr(
        mailbox, "send", lambda *_: SendResult(ok=False, retryable=False, error_kind="auth")
    )
    assert client.post("/api/auth/code", json={"email": EMAIL}).status_code == 202
    assert "login_code_delivery_failed reason=auth" in caplog.text
    assert EMAIL not in caplog.text


def test_sair_encerra_a_sessao_no_servidor(client, mailbox):
    sign_in(client, mailbox)
    cookie = client.cookies[server.SESSION_COOKIE]
    client.post("/api/auth/logout")
    client.cookies.clear()
    client.cookies.set(server.SESSION_COOKIE, cookie)
    assert client.get("/api/auth/me").json()["authenticated"] is False


def test_sair_encerra_tambem_a_sessao_enviada_no_cabecalho(client, mailbox):
    sign_in(client, mailbox)
    headers = {server.TOKEN_HEADER: client.cookies[server.SESSION_COOKIE]}
    client.cookies.clear()
    assert client.get("/api/auth/me", headers=headers).json()["authenticated"] is True
    client.post("/api/auth/logout", headers=headers)
    assert client.get("/api/auth/me", headers=headers).json()["authenticated"] is False


def test_encerrar_todos_derruba_a_sessao_e_o_ticket_mas_nao_o_token(client, mailbox):
    sign_in(client, mailbox)
    ticket = client.post("/api/auth/ws-ticket").json()["ticket"]
    assert client.post("/api/auth/sessions/revoke", json={}).json() == {"revoked": 1}
    assert client.get("/api/sessions").status_code == 401
    with (
        pytest.raises(WebSocketDisconnect) as closed,
        client.websocket_connect(f"/ws/chat?token={ticket}") as ws,
    ):
        ws.receive_text()
    assert closed.value.code == 4401
    client.cookies.clear()
    by_token = client.get("/api/sessions", headers={server.TOKEN_HEADER: server.SESSION_TOKEN})
    assert by_token.status_code != 401


def test_socket_aberto_nao_aceita_mensagem_depois_de_a_sessao_ser_encerrada(client, mailbox, store):
    sign_in(client, mailbox)
    ticket = client.post("/api/auth/ws-ticket").json()["ticket"]
    with client.websocket_connect(f"/ws/chat?token={ticket}") as ws:
        ws.send_json({"type": "ping"})
        assert ws.receive_json() == {"type": "pong"}
        store.revoke_sessions(store.active_user().id)
        ws.send_json({"type": "message", "session_id": "conv-1", "content": "oi"})
        with pytest.raises(WebSocketDisconnect) as closed:
            ws.receive_json()
    assert closed.value.code == 4401


@pytest.mark.parametrize("damage", ["corrupt", "unreadable"])
def test_banco_de_login_quebrado_nao_impede_a_entrada_pelo_token(client, tmp_path, damage):
    database = tmp_path / "identity.db"
    if damage == "corrupt":
        database.write_bytes(b"lixo" * 1024)
    else:
        database.unlink()
        database.mkdir()
    client.cookies.set(server.SESSION_COOKIE, "sessao-antiga")
    assert client.get("/api/auth/me").json()["code_login"] is False
    assert client.get("/api/sessions").status_code == 401
    assert client.post("/api/auth/code", json={"email": EMAIL}).status_code == 503
    verify = client.post("/api/auth/verify", json={"challenge": "a", "code": "123456"})
    assert verify.status_code == 503
    client.cookies.clear()
    assert client.post("/api/auth/login", json={"token": server.SESSION_TOKEN}).status_code == 200
    assert client.get("/api/auth/me").json()["authenticated"] is True
    assert client.get("/api/auth/sessions").status_code == 503
    assert client.post("/api/auth/sessions/revoke", json={}).status_code == 503
    assert client.post("/api/auth/logout").status_code == 200


def test_chave_invalida_deixa_o_codigo_indisponivel_sem_erro_interno(client, tmp_path):
    (tmp_path / "identity.key").write_bytes(b"curta")
    response = client.post("/api/auth/code", json={"email": EMAIL})
    assert (response.status_code, response.json()) == (503, {"error": "code_login_unavailable"})


@pytest.mark.parametrize("route", ["code", "verify", "login"])
def test_entrada_malformada_nao_volta_na_resposta(client, route):
    body = b'{"email": "\\ud800", "challenge": "\\ud800", "code": "\\ud800", "token": 314159}'
    headers = {"Content-Type": "application/json"}
    response = client.post(f"/api/auth/{route}", content=body, headers=headers)
    assert (response.status_code, response.json()) == (422, {"error": "invalid_request"})


def test_assinatura_do_runtime_cai_com_a_sessao(client, mailbox, store, app_state_patcher):
    class Runtime:
        async def subscribe(self, _session_id, _cursor):
            store.revoke_sessions(store.active_user().id)
            yield object()  # não chega a ser serializado: a sessão já caiu

    app_state_patcher.set(server.app.state, "runtime_client", Runtime())
    sign_in(client, mailbox)
    ticket = client.post("/api/auth/ws-ticket").json()["ticket"]
    with client.websocket_connect(f"/ws/runtime?token={ticket}") as ws:
        ws.send_json({"type": "subscribe", "session_id": "s1"})
        with pytest.raises(WebSocketDisconnect) as closed:
            ws.receive_json()
    assert closed.value.code == 4401


def test_saida_que_o_banco_nao_confirma_e_avisada_e_apaga_o_cookie(client, mailbox, monkeypatch):
    sign_in(client, mailbox)

    def busy(*_):
        raise sqlite3.OperationalError("database is locked")

    monkeypatch.setattr(IdentityStore, "logout", busy)
    response = client.post("/api/auth/logout")
    assert (response.status_code, response.json()) == (503, {"error": "session_not_revoked"})
    assert "Max-Age=0" in response.headers["set-cookie"]


def test_campo_com_nome_errado_nao_encerra_todas_as_sessoes(client, mailbox):
    sign_in(client, mailbox)
    response = client.post("/api/auth/sessions/revoke", json={"sessionId": "abc"})
    assert response.status_code == 422
    assert client.get("/api/auth/me").json()["authenticated"] is True


def test_encerrar_um_aparelho_preserva_o_ticket_dos_outros(client, mailbox, store):
    sign_in(client, mailbox)
    ticket = client.post("/api/auth/ws-ticket").json()["ticket"]
    later = IdentityStore(store._home, clock=lambda: time.time() + 61)
    issued = later.request_code(EMAIL, source="celular")
    phone = later.session_id(later.verify_code(issued.challenge, issued.code))
    assert client.post("/api/auth/sessions/revoke", json={"session_id": phone}).json() == {
        "revoked": 1
    }
    other = TestClient(server.app)
    other.post("/api/auth/login", json={"token": server.SESSION_TOKEN})
    other.post("/api/auth/logout")
    with client.websocket_connect(f"/ws/chat?token={ticket}") as ws:
        ws.send_json({"type": "ping"})
        assert ws.receive_json() == {"type": "pong"}


def test_token_fora_do_ascii_e_recusado_sem_erro_interno(client):
    assert client.post("/api/auth/login", json={"token": "inválido"}).status_code == 401
    assert client.get("/api/auth/me?token=inválido").json()["authenticated"] is False


def test_sair_com_o_banco_ausente_nao_confirma_o_fim_da_sessao(client, mailbox, store, tmp_path):
    sign_in(client, mailbox)
    store._path.rename(tmp_path / "guardado.db")
    assert client.post("/api/auth/logout").status_code == 503


def test_sessao_encerrada_no_meio_do_pedido_nao_age_na_conta_ativa(client, mailbox, monkeypatch):
    sign_in(client, mailbox)
    # O middleware já autorizou; a sessão deixa de valer antes de a rota rodar.
    monkeypatch.setattr(IdentityStore, "session_user", lambda *_: None)
    monkeypatch.setattr(server, "credential_ok", lambda *_: True)
    assert client.post("/api/auth/sessions/revoke", json={}).json() == {"revoked": 0}
    assert client.get("/api/auth/sessions").json()["user"] is None
