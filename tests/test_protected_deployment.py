import os
import socket
import subprocess
import time
from concurrent.futures import ThreadPoolExecutor
from ipaddress import IPv4Address
from pathlib import Path

import pytest
import yaml

ROOT = Path(__file__).resolve().parents[1]


def test_compose_protegido_isola_ledger_canal_catalogo_e_perfis_legados(tmp_path):
    command = ["docker", "compose", "-f", str(ROOT / "compose.protected-chat.yaml"), "config"]
    config = subprocess.run(
        command,
        env={
            **os.environ,
            "KAIROS_E14B_IMAGE": "kairos:fixture",
            "KAIROS_E14B_DIRECTORY": str(tmp_path),
            "KAIROS_E14B_NETWORK": "fixture",
            "KAIROS_E14B_ORIGIN": "https://fixture.invalid",
            "KAIROS_WEB_PROTECTED_PROXY_IP": "172.30.0.2",
            "KAIROS_E14B_BIND_IP": "172.30.0.3",
            "KAIROS_E14B_SESSION": "protected_" + "a" * 32,
            "KAIROS_E14B_FILENAME": "notes.txt",
            "KAIROS_E14B_PROVIDER": "openrouter",
            "KAIROS_E14B_MODEL": "test/model",
        },
        capture_output=True,
        text=True,
        check=True,
    )
    services = yaml.safe_load(config.stdout)["services"]
    assert set(services) == {"protected-web", "protected-executor"}
    web, executor = services["protected-web"], services["protected-executor"]
    for service in (web, executor):
        assert service["read_only"] and "ALL" in service["cap_drop"]
        assert not (service.get("ports") or service.get("privileged") or service.get("group_add"))
        assert all(Path(mount["source"]).parent == tmp_path for mount in service["volumes"])
    assert web["user"] != executor["user"]
    assert executor["network_mode"] == "none"
    assert web["networks"]["protected-proxy"]["ipv4_address"] == "172.30.0.3"
    assert web["environment"]["KAIROS_E14B_BIND_IP"] == "172.30.0.3"
    assert web["healthcheck"]["test"][-1] == "http://172.30.0.3:8443/api/health"
    web_mounts = {mount["target"]: mount for mount in web["volumes"]}
    executor_mounts = {mount["target"]: mount for mount in executor["volumes"]}
    assert "/catalog" not in web_mounts and "/catalog" in executor_mounts
    assert web_mounts["/protected-channel"]["read_only"]
    assert web_mounts["/protected-state"]["source"] == executor_mounts["/protected-state"]["source"]
    assert all(
        table["/protected-inventory"]["read_only"] for table in (web_mounts, executor_mounts)
    )


@pytest.fixture
def preserve_umask():
    previous = os.umask(0o007)
    try:
        yield
    finally:
        os.umask(previous)


def test_coordenador_escuta_apenas_no_ipv4_da_bridge(monkeypatch, preserve_umask):
    from kairos_web import protected_deployment

    monkeypatch.setenv("KAIROS_WEB_PROTECTED_PROXY_IP", "172.30.0.2")
    monkeypatch.setenv("KAIROS_E14B_BIND_IP", "172.30.0.3")
    dashboard = object()
    monkeypatch.setattr(protected_deployment, "protected_dashboard", lambda: dashboard)
    launches = []
    monkeypatch.setattr(
        protected_deployment.uvicorn,
        "run",
        lambda app, **settings: launches.append((app, settings)),
    )

    assert protected_deployment.main() == 0
    assert launches == [(dashboard, {"host": "172.30.0.3", "port": 8443, "proxy_headers": False})]


@pytest.mark.parametrize(
    "address",
    [None, str(IPv4Address(socket.INADDR_ANY)), "127.0.0.1", "::", "172.30.0.2", "8.8.8.8"],
)
def test_coordenador_recusa_bind_invalido_antes_de_iniciar(monkeypatch, preserve_umask, address):
    from kairos_web import protected_deployment

    monkeypatch.setenv("KAIROS_WEB_PROTECTED_PROXY_IP", "172.30.0.2")
    if address is None:
        monkeypatch.delenv("KAIROS_E14B_BIND_IP", raising=False)
    else:
        monkeypatch.setenv("KAIROS_E14B_BIND_IP", address)

    def unexpected_launch():
        pytest.fail("Bind inválido chegou à inicialização do dashboard")

    monkeypatch.setattr(protected_deployment, "protected_dashboard", unexpected_launch)
    assert protected_deployment.main() == 1


def test_peer_incorreto_recusado_antes_de_ler_o_pedido():
    from kairos_integration.protected_channel import handle_executor_connection, receive_message

    coordinator, executor = socket.socketpair()
    with coordinator, executor:
        coordinator.settimeout(1)
        executor.settimeout(1)
        handle_executor_connection(executor, os.getuid() + 1, None, "", None)
        assert receive_message(coordinator) == {"error": "denied"}


def test_prontidao_exige_resposta_do_executor_e_recusa_socket_residual(tmp_path):
    from kairos_integration.protected_channel import (
        CatalogDestination,
        SocketProtectedWriter,
        handle_executor_connection,
    )

    endpoint = tmp_path / "executor.sock"
    writer = SocketProtectedWriter(
        endpoint, os.getuid(), None, CatalogDestination("notes.txt", "a" * 32)
    )
    with socket.socket(socket.AF_UNIX) as listener:
        listener.bind(str(endpoint))
        listener.listen()
        listener.settimeout(2)
        with ThreadPoolExecutor(max_workers=1) as pool:
            readiness = pool.submit(writer.ready)
            connection, _ = listener.accept()
            with connection:
                connection.settimeout(2)
                handle_executor_connection(connection, os.getuid(), None, "", None)
            assert readiness.result(timeout=2)
    assert endpoint.is_socket()
    assert not writer.ready()


def test_boot_do_executor_desativa_concessao_anterior(tmp_path, monkeypatch):
    from kairos_integration import protected_executor
    from kairos_state.repositories.chat_approvals import ChatApprovalDenied, ChatApprovalLedger

    monkeypatch.setattr(protected_executor, "EXECUTOR_UID", os.getuid())
    monkeypatch.setattr(protected_executor, "PROTECTED_GID", os.getgid())
    tmp_path.chmod(0o2770)
    database = tmp_path / "chat.db"
    database.touch()
    database.chmod(0o660)
    monkeypatch.setattr(protected_executor, "DATABASE", database)
    ledger = ChatApprovalLedger(database)
    session = "protected_" + "a" * 32

    protected_executor._initialize(session, ledger)
    ledger.register_catalog(session, b"r" * 32, "notes.txt", "Projeto", "Catálogo")
    ledger.grant_catalog(session, b"r" * 32, b"d" * 32, expires_at=time.time() + 600)
    assert ledger.scope_generation(session)
    protected_executor._initialize(session, ledger)
    with pytest.raises(ChatApprovalDenied):
        ledger.scope_generation(session)


def test_cadastro_e_grant_sao_distintos_e_geracao_antiga_e_recusada(tmp_path):
    from contextlib import closing

    from kairos_state.connection import connect, initialize_schema
    from kairos_state.repositories import SessionRepository
    from kairos_state.repositories.chat_approvals import ChatApprovalDenied, ChatApprovalLedger

    database = tmp_path / "protected.db"
    session = "protected_" + "a" * 32
    legacy = "protected_" + "b" * 32
    with closing(connect(database)) as db:
        initialize_schema(db)
        SessionRepository(db).ensure(legacy, "telegram")
    ledger = ChatApprovalLedger(database)
    ledger.initialize()
    registered, mounted = b"r" * 32, b"m" * 32
    expires_at = time.time() + 600

    with pytest.raises(ChatApprovalDenied):
        ledger.grant_catalog(session, registered, mounted, expires_at=expires_at)
    with pytest.raises(ChatApprovalDenied):
        ledger.register_catalog(legacy, registered, "notes.txt", "Projeto", "Catálogo")

    ledger.register_catalog(session, registered, "notes.txt", "Projeto", "Catálogo")
    original = ledger.catalog(session).generation
    with pytest.raises(ChatApprovalDenied):
        ledger.scope_generation(session)
    with pytest.raises(ChatApprovalDenied):
        ledger.grant_catalog(session, b"x" * 32, mounted, expires_at=expires_at)
    ledger.grant_catalog(session, registered, mounted, expires_at=expires_at)
    ledger.verify_catalog(session, registered, original)
    ledger.retire_catalog(session)
    with pytest.raises(ChatApprovalDenied):
        ledger.scope_generation(session)

    ledger.register_catalog(session, registered, "notes.txt", "Projeto", "Novo catálogo")
    assert ledger.catalog(session).generation != original
    with pytest.raises(ChatApprovalDenied):
        ledger.verify_catalog(session, registered, original)


@pytest.fixture
def deployed_catalog(tmp_path, monkeypatch):
    from contextlib import closing
    from decimal import Decimal

    from test_chat_search_loop import RoundGateway
    from test_web_protected_chat import FILE, ORIGIN, SESSION, round_for

    from kairos_providers.catalog import ModelCatalog
    from kairos_providers.contracts import (
        CatalogModel,
        CatalogOrigin,
        ModelCapabilities,
        ModelPrice,
        ProviderModelRef,
    )
    from kairos_providers.gateway import ProviderCatalogResult
    from kairos_state.connection import connect, initialize_schema
    from kairos_state.repositories.chat_approvals import ChatApprovalLedger
    from kairos_tools.protected_chat_create import ProtectedChatCreate
    from kairos_web import protected_deployment, protected_models, server

    clock = [time.monotonic(), time.time()]

    class Gateway(RoundGateway):
        closed = False
        credentials = "configured"
        refresh_count = 0
        catalog_source = CatalogOrigin.DYNAMIC
        catalog_expiry = None
        refresh_failure = None
        has_saved_catalog = False

        def __init__(self, rounds):
            super().__init__(rounds)
            self.catalog = ModelCatalog()
            self.models = tuple(
                CatalogModel(
                    ProviderModelRef("openrouter", model),
                    model,
                    ModelCapabilities(chat=True, tools=tools),
                    price=ModelPrice(prompt=Decimal("0.01")),
                )
                for model, tools in (
                    ("test/model", True),
                    ("test/next", True),
                    ("test/no-tools", None),
                )
            )
            self.catalog.merge(self.models, origin=CatalogOrigin.DYNAMIC)

        async def refresh(self, provider):
            assert provider == "openrouter"
            self.refresh_count += 1
            if self.refresh_failure is not None:
                raise self.refresh_failure
            self.catalog.merge(self.models, origin=self.catalog_source)
            expiry = self.catalog_expiry if self.catalog_expiry is not None else clock[1] + 3600
            return ProviderCatalogResult(self.models, self.catalog_source, expiry)

        def cached_catalog(self, provider):
            assert provider == "openrouter"
            if not self.has_saved_catalog:
                return ProviderCatalogResult((), CatalogOrigin.CACHE)
            return ProviderCatalogResult(self.models, CatalogOrigin.CACHE, clock[1] + 3600)

        def has_active_credential(self, provider):
            assert provider == "openrouter"
            return self.credentials == "configured"

        async def aclose(self):
            self.closed = True

    database = tmp_path / "chat.db"
    channel = tmp_path / "executor.sock"
    home = tmp_path / "web-home"
    home.mkdir()
    token = "t" * 64
    token_file = home / "web-token"
    token_file.write_text(token)
    token_file.chmod(0o600)
    monkeypatch.setattr(server, "SESSION_TOKEN", token)
    monkeypatch.setattr(protected_deployment, "WEB_HOME", home)
    monkeypatch.setattr(protected_deployment, "DATABASE", database)
    monkeypatch.setattr(protected_deployment, "CHANNEL", channel)
    monkeypatch.setattr(protected_deployment, "COORDINATOR_UID", os.getuid())
    monkeypatch.setattr(protected_deployment, "EXECUTOR_UID", os.getuid())
    # A composição Docker atesta as montagens. O ensaio abaixo usa o socket e o banco reais.
    monkeypatch.setattr(protected_deployment, "environment", lambda uid: (SESSION, FILE))
    proxy = "172.30.0.2"
    for name, value in {
        "KAIROS_HOME": str(home),
        "KAIROS_WEB_HTTP_COOKIE_HOST": "none",
        "KAIROS_WEB_PROTECTED_PROXY_IP": proxy,
        "KAIROS_E14B_ORIGIN": ORIGIN,
        "KAIROS_E14B_PROVIDER": "openrouter",
        "KAIROS_E14B_MODEL": "test/model",
    }.items():
        monkeypatch.setenv(name, value)
    monkeypatch.delenv("KAIROS_WEB_TOKEN", raising=False)
    monkeypatch.delenv("KAIROS_PROTECTED_WORKSPACE_INVENTORY", raising=False)

    with closing(connect(database)) as connection:
        initialize_schema(connection)
    ledger = ChatApprovalLedger(database)
    ledger.initialize()
    catalog = tmp_path / "catalog"
    catalog.mkdir(mode=0o700)
    writer = ProtectedChatCreate(ledger, b"test catalog key" * 2)
    target = writer.observe(catalog, FILE)
    writer.register_catalog(SESSION, target, "Projeto", "Catálogo privado")
    writer.grant_catalog(SESSION, target, expires_at=time.time() + 120)
    gateway = Gateway([round_for()])

    def advance_catalog_clock(seconds=7200):
        clock[0] += seconds
        clock[1] += seconds

    monkeypatch.setattr(protected_models, "monotonic", lambda: clock[0])
    monkeypatch.setattr(protected_models, "time", lambda: clock[1])
    gateway.advance_catalog_clock = advance_catalog_clock
    return (
        protected_deployment.protected_dashboard(gateway=gateway),
        gateway,
        channel,
        writer,
        target,
        proxy,
        token,
    )


@pytest.fixture
def catalog_server(deployed_catalog):
    from threading import Event

    from test_web_protected_chat import SESSION

    from kairos_integration.protected_channel import handle_executor_connection

    app, gateway, channel, writer, target, proxy, token = deployed_catalog
    stopping = Event()
    with socket.socket(socket.AF_UNIX) as listener, ThreadPoolExecutor(max_workers=1) as pool:
        listener.bind(str(channel))
        listener.listen()
        listener.settimeout(0.1)

        def serve():
            while not stopping.is_set():
                try:
                    connection, _ = listener.accept()
                except TimeoutError:
                    continue
                with connection:
                    connection.settimeout(2)
                    handle_executor_connection(connection, os.getuid(), writer, SESSION, target)

        worker = pool.submit(serve)
        try:
            yield app, gateway, target.root / target.relative, proxy, token
        finally:
            stopping.set()
            worker.result(timeout=3)


def test_coordenador_autentica_e_executa_catalogo_pelo_socket_local(catalog_server):
    from starlette.testclient import TestClient
    from test_web_protected_chat import ORIGIN, SESSION, _message, _path, _receive_until

    from kairos_tools.protected_chat_create import TEMPLATE
    from kairos_web import server
    from kairos_web.protected_chat import SUBPROTOCOL

    app, gateway, destination, proxy, token = catalog_server
    with TestClient(app, base_url="http://example.test", client=(proxy, 12000)) as client:
        assert client.get("/api/health").json() == {"status": "ok"}
        assert client.get("/").status_code == 403
        client.headers.update({"Origin": ORIGIN, "X-Forwarded-Proto": "https"})
        assert client.get("/").status_code == 200
        assert not client.get("/api/auth/me").json()["authenticated"]
        response = client.post("/api/auth/login", json={"token": token})
        assert response.status_code == 200
        assert "Secure" in response.headers["set-cookie"]
        client.headers["Cookie"] = f"{server.SESSION_COOKIE}={token}"
        assert client.get("/api/auth/me").json()["protected_session"] == SESSION
        assert client.get("/api/runtime/status").status_code == 404
        with client.websocket_connect("/ws/chat", subprotocols=[SUBPROTOCOL]) as ws:
            assert ws.accepted_subprotocol == SUBPROTOCOL
            _message(ws)
            approval = _receive_until(ws, "tool_approval_request")[-1]
            path = _path(approval["approval_id"])
            assert client.post(path + "/status", json={}).json()["state"] == "pending"
            assert not destination.exists()
            assert client.post(path, json={"decision": "allow"}).status_code == 200
            _receive_until(ws, "turn_end")
            assert client.post(path + "/status", json={}).json()["state"] == "succeeded"
            assert destination.read_bytes() == TEMPLATE
        assert client.post("/api/auth/logout").status_code == 200
    assert gateway.closed
    assert len(gateway.requests) == 1


def _model_client(app, proxy, token):
    from starlette.testclient import TestClient
    from test_web_protected_chat import ORIGIN

    from kairos_web import server

    return TestClient(
        app,
        base_url="http://example.test",
        client=(proxy, 12000),
        headers={
            "Origin": ORIGIN,
            "X-Forwarded-Proto": "https",
            "Cookie": f"{server.SESSION_COOKIE}={token}",
        },
    )


def test_coordenador_entrega_grafo_de_modulos_versionado(deployed_catalog):
    import re
    from urllib.parse import urljoin

    app, _, _, _, _, proxy, token = deployed_catalog
    with _model_client(app, proxy, token) as client:
        page = client.get("/")
        assert page.status_code == 200
        assert page.headers.get("cache-control") == "no-cache"
        match = re.search(r'import \{ iniciar \} from "([^"]+)"', page.text)
        assert match is not None
        entry = match.group(1)
        assert entry != "/ui/js/app.js"
        for module in (entry, urljoin(entry, "./views/chat.js"), urljoin(entry, "./api.js")):
            result = client.get(module)
            assert result.status_code == 200
            assert "javascript" in result.headers["content-type"]


def test_coordenador_texto_sem_grant_respeita_retirada_do_catalogo(deployed_catalog):
    from test_web_protected_chat import SENTINEL, SESSION, _message, _receive_until, _text_message

    from kairos_providers import ProviderEvent, ProviderModelRef
    from kairos_web.protected_chat import SUBPROTOCOL

    app, gateway, _, writer, target, proxy, token = deployed_catalog
    writer.ledger.revoke(SESSION)
    gateway.rounds = iter(
        (
            [
                ProviderEvent(kind="text_delta", text="Olá!"),
                ProviderEvent(kind="reasoning_delta", reasoning=SENTINEL),
                ProviderEvent(kind="finish", finish_reason="stop"),
            ],
        )
    )
    with (
        _model_client(app, proxy, token) as client,
        client.websocket_connect("/ws/chat", subprotocols=[SUBPROTOCOL]) as ws,
    ):
        _text_message(ws)
        reply = _receive_until(ws, "turn_end")
        assert [frame["type"] for frame in reply] == ["turn_start", "delta", "turn_end"]
        assert reply[1]["text"] == "Olá!" and SENTINEL not in repr(reply)
        _message(ws)
        assert _receive_until(ws, "turn_error")[-1]["error_kind"] == "approval_not_found"
        writer.ledger.retire_catalog(SESSION)
        _text_message(ws)
        assert _receive_until(ws, "turn_error")[-1]["error_kind"] == "approval_not_found"
    (request,) = gateway.requests
    assert request.model == ProviderModelRef("openrouter", "test/model") and request.tools == ()
    (message,) = request.messages
    assert message.role == "user" and message.content[0].value == "Olá"
    assert not (target.root / target.relative).exists()


@pytest.mark.parametrize("failure", ["policy", "rate_limit", "incompatible"])
def test_coordenador_texto_contabiliza_uso_quando_recusa_resposta(deployed_catalog, failure):
    from contextlib import closing

    from test_web_protected_chat import SENTINEL, SESSION, _receive_until, _text_message

    from kairos_providers import (
        CanonicalToolCall,
        ProviderError,
        ProviderErrorKind,
        ProviderEvent,
        TokenUsage,
    )
    from kairos_state.connection import connect
    from kairos_web.protected_chat import SUBPROTOCOL
    from kairos_web.protected_deployment import DATABASE

    app, gateway, _, writer, target, proxy, token = deployed_catalog
    writer.ledger.revoke(SESSION)
    failure_event = (
        ProviderEvent(kind="tool_call", tool_call=CanonicalToolCall("call", "write_file", SENTINEL))
        if failure == "incompatible"
        else ProviderError(ProviderErrorKind(failure), SENTINEL, retryable=True)
    )
    gateway.rounds = iter(
        (
            [
                ProviderEvent(kind="text_delta", text=SENTINEL),
                ProviderEvent(kind="usage", usage=TokenUsage(input_tokens=17, output_tokens=3)),
                failure_event,
            ],
        )
    )
    with (
        _model_client(app, proxy, token) as client,
        client.websocket_connect("/ws/chat", subprotocols=[SUBPROTOCOL]) as ws,
    ):
        _text_message(ws)
        frames = _receive_until(ws, "turn_error")
        assert frames[-1]["error_kind"] == f"provider_{failure}"
    assert [frame["type"] for frame in frames] == ["turn_start", "turn_error"]
    with closing(connect(DATABASE)) as connection:
        row = connection.execute(
            "SELECT api_call_count,input_tokens,output_tokens FROM session_model_usage WHERE session_id=?",
            (SESSION,),
        ).fetchone()
        assert row is not None and tuple(row) == (1, 17, 3)
        assert SENTINEL not in "\n".join(connection.iterdump())
    assert SENTINEL not in repr(frames)
    assert len(gateway.requests) == 1 and not (target.root / target.relative).exists()


@pytest.mark.parametrize("failure", ["provider", "timeout", "executor"])
def test_coordenador_contabiliza_uso_quando_solicitacao_protegida_falha(deployed_catalog, failure):
    from contextlib import closing

    from test_web_protected_chat import SENTINEL, SESSION, _message, _receive_until, round_for

    from kairos_providers import ProviderError, ProviderErrorKind
    from kairos_state.connection import connect
    from kairos_web.protected_chat import SUBPROTOCOL
    from kairos_web.protected_deployment import DATABASE

    app, gateway, channel, _, target, proxy, token = deployed_catalog
    events = round_for()
    if failure == "provider":
        events[-1] = ProviderError(ProviderErrorKind.NETWORK, SENTINEL, retryable=True)
    elif failure == "timeout":
        events[-1] = TimeoutError(SENTINEL)
    # Uma proposta completa abre o canal real. O executor indisponível não pode
    # autorizar a criação nem descartar os números já reportados pelo provedor.
    assert not channel.exists()
    gateway.rounds = iter((events,))
    with (
        _model_client(app, proxy, token) as client,
        client.websocket_connect("/ws/chat", subprotocols=[SUBPROTOCOL]) as ws,
    ):
        _message(ws)
        frames = _receive_until(ws, "turn_error")
        assert [frame["type"] for frame in frames] == ["turn_start", "turn_error"]
        assert frames[-1]["error_kind"] == "protected_unavailable"
        with closing(connect(DATABASE)) as connection:
            row = connection.execute(
                "SELECT api_call_count,input_tokens,output_tokens FROM session_model_usage WHERE session_id=?",
                (SESSION,),
            ).fetchone()
            assert row is not None and tuple(row) == (1, 3, 2)
            assert connection.execute("SELECT 1 FROM chat_write_intents").fetchone() is None
            assert SENTINEL not in "\n".join(connection.iterdump())
    assert SENTINEL not in repr(frames)
    assert len(gateway.requests) == 1 and not (target.root / target.relative).exists()


def _reject_assistant_messages(database):
    from contextlib import closing

    from kairos_state.connection import connect

    with closing(connect(database)) as connection:
        connection.execute(
            """CREATE TRIGGER reject_assistant_message BEFORE INSERT ON messages
               WHEN NEW.role = 'assistant'
               BEGIN SELECT RAISE(ABORT, 'falha na gravação do histórico'); END"""
        )


@pytest.mark.parametrize("provider_fails", [False, True])
def test_coordenador_texto_contabiliza_uso_quando_historico_falha(deployed_catalog, provider_fails):
    from contextlib import closing

    from test_web_protected_chat import SENTINEL, SESSION, _receive_until, _text_message

    from kairos_providers import ProviderError, ProviderErrorKind, ProviderEvent, TokenUsage
    from kairos_state.connection import connect
    from kairos_web.protected_chat import SUBPROTOCOL
    from kairos_web.protected_deployment import DATABASE

    app, gateway, _, writer, target, proxy, token = deployed_catalog
    writer.ledger.revoke(SESSION)
    _reject_assistant_messages(DATABASE)
    ending = (
        ProviderError(ProviderErrorKind.NETWORK, SENTINEL, retryable=True)
        if provider_fails
        else ProviderEvent(kind="finish", finish_reason="stop")
    )
    gateway.rounds = iter(
        (
            [
                ProviderEvent(kind="text_delta", text=SENTINEL),
                ProviderEvent(kind="usage", usage=TokenUsage(input_tokens=17, output_tokens=3)),
                ending,
            ],
        )
    )
    with (
        _model_client(app, proxy, token) as client,
        client.websocket_connect("/ws/chat", subprotocols=[SUBPROTOCOL]) as ws,
    ):
        _text_message(ws)
        frames = _receive_until(ws, "turn_error")
        assert [frame["type"] for frame in frames] == ["turn_start", "turn_error"]
        assert frames[-1]["error_kind"] == "protected_unavailable"
        with closing(connect(DATABASE)) as connection:
            assert (
                connection.execute(
                    "SELECT 1 FROM messages WHERE session_id=? AND role='assistant'", (SESSION,)
                ).fetchone()
                is None
            )
            row = connection.execute(
                "SELECT api_call_count,input_tokens,output_tokens FROM session_model_usage WHERE session_id=?",
                (SESSION,),
            ).fetchone()
            assert row is not None and tuple(row) == (1, 17, 3)
    assert SENTINEL not in repr(frames)
    assert len(gateway.requests) == 1 and not (target.root / target.relative).exists()


def _pause_protected_commit(monkeypatch, paused):
    import asyncio

    from kairos_integration.persistence import SQLiteAsyncInteractionPersistence
    from kairos_integration.protected_chat import ProtectedChatConnection

    resume_commit = asyncio.Event()
    append = SQLiteAsyncInteractionPersistence.append_turn_message
    close_connection = ProtectedChatConnection.close

    async def wait_after_append(persistence, *args, **kwargs):
        message_id = await append(persistence, *args, **kwargs)
        paused.set()
        await resume_commit.wait()
        return message_id

    async def release_after_close(connection):
        await close_connection(connection)
        asyncio.get_running_loop().call_soon(resume_commit.set)

    monkeypatch.setattr(SQLiteAsyncInteractionPersistence, "append_turn_message", wait_after_append)
    monkeypatch.setattr(ProtectedChatConnection, "close", release_after_close)


@pytest.mark.parametrize(
    ("phase", "history_fails"), [("provider", False), ("commit", False), ("provider", True)]
)
def test_coordenador_texto_contabiliza_uso_ao_desconectar(
    deployed_catalog, monkeypatch, phase, history_fails
):
    import asyncio
    from contextlib import closing
    from threading import Event

    from test_web_protected_chat import SENTINEL, SESSION, _text_message

    from kairos_providers import ProviderEvent, TokenUsage
    from kairos_state.connection import connect
    from kairos_web.protected_chat import SUBPROTOCOL
    from kairos_web.protected_deployment import DATABASE

    app, gateway, _, writer, target, proxy, token = deployed_catalog
    writer.ledger.revoke(SESSION)
    if history_fails:
        _reject_assistant_messages(DATABASE)
    paused = Event()
    drained = Event()

    if phase == "provider":

        async def provider_stream(request):
            gateway.requests.append(request)
            yield ProviderEvent(kind="text_delta", text=SENTINEL)
            yield ProviderEvent(kind="usage", usage=TokenUsage(input_tokens=17, output_tokens=3))
            paused.set()
            await asyncio.Future()

        gateway.stream = provider_stream
    else:
        gateway.rounds = iter(
            (
                [
                    ProviderEvent(kind="text_delta", text="Olá!"),
                    ProviderEvent(kind="usage", usage=TokenUsage(input_tokens=17, output_tokens=3)),
                    ProviderEvent(kind="finish", finish_reason="stop"),
                ],
            )
        )
        _pause_protected_commit(monkeypatch, paused)

    async def observed_app(scope, receive, send):
        try:
            await app(scope, receive, send)
        finally:
            if scope["type"] == "websocket":
                drained.set()

    with (
        _model_client(observed_app, proxy, token) as client,
        client.websocket_connect("/ws/chat", subprotocols=[SUBPROTOCOL]) as ws,
    ):
        _text_message(ws)
        assert ws.receive_json()["type"] == "turn_start"
        assert paused.wait(timeout=5)
        ws.close()
        assert drained.wait(timeout=5)
    with closing(connect(DATABASE)) as connection:
        row = connection.execute(
            "SELECT api_call_count,input_tokens,output_tokens FROM session_model_usage WHERE session_id=?",
            (SESSION,),
        ).fetchone()
        assert row is not None and tuple(row) == (1, 17, 3)
        assert SENTINEL not in "\n".join(connection.iterdump())
    assert len(gateway.requests) == 1 and not (target.root / target.relative).exists()


def test_modelo_protegido_salva_e_carrega_sem_inferencia(deployed_catalog):
    from test_web_protected_chat import SESSION

    from kairos_state.repositories.chat_approvals import ChatApprovalDenied
    from kairos_web.protected_deployment import protected_dashboard

    app, gateway, _, writer, _, proxy, token = deployed_catalog
    writer.ledger.revoke(SESSION)
    path = "/api/protected/models"
    with _model_client(app, proxy, token) as client:
        response = client.get(path, headers={"Origin": ""})
        assert response.status_code == 200
        assert response.json()["selected"]["model"] == "test/model"
        assert {model["model"] for model in response.json()["models"]} == {
            "test/model",
            "test/next",
        }
        assert client.post(path, json={"provider": "openrouter", "model": "test/next"}).json() == {
            "provider": "openrouter",
            "model": "test/next",
        }
    restarted_gateway = type(gateway)([])
    with _model_client(protected_dashboard(gateway=restarted_gateway), proxy, token) as client:
        assert client.get(path).json()["selected"]["model"] == "test/next"
    with pytest.raises(ChatApprovalDenied):
        writer.ledger.scope_generation(SESSION)
    assert gateway.requests == []
    assert restarted_gateway.requests == []


def test_modelo_protegido_recusa_origem_indevida_e_modelo_inelegivel(deployed_catalog):
    app, _, _, _, _, proxy, token = deployed_catalog
    path = "/api/protected/models"
    model = {"provider": "openrouter", "model": "test/next"}
    with _model_client(app, proxy, token) as client:
        assert client.get(path, headers={"Cookie": ""}).status_code == 401
        assert client.post(path, json=model, headers={"Cookie": ""}).status_code == 401
        for origin in ("", "https://other.test"):
            assert client.post(path, json=model, headers={"Origin": origin}).status_code == 403
        origin = client.headers.pop("Origin")
        assert client.post(path, json=model).status_code == 403
        client.headers["Origin"] = origin
        assert (
            client.post(path, json=model, headers={"X-Forwarded-Proto": "http"}).status_code == 403
        )
        assert client.post(path, json={**model, "session_id": "another"}).status_code == 400
        for invalid in (
            {"provider": "another", "model": "test/next"},
            {"provider": "openrouter", "model": "test/no-tools"},
        ):
            assert client.post(path, json=invalid).status_code == 422
        assert client.get(path).json()["selected"]["model"] == "test/model"


@pytest.mark.parametrize("in_catalog", [False, True])
def test_custo_desconhecido_do_padrao_so_permite_opcoes_gratuitas(
    deployed_catalog, monkeypatch, in_catalog
):
    from kairos_providers.contracts import CatalogModel, ModelCapabilities, ProviderModelRef
    from kairos_web.protected_deployment import protected_dashboard

    _, gateway, _, _, _, proxy, token = deployed_catalog
    default = "test/provisioned" if in_catalog else "test/provisioned:free"
    monkeypatch.setenv("KAIROS_E14B_MODEL", default)
    if in_catalog:
        gateway.models += (
            CatalogModel(
                ProviderModelRef("openrouter", default),
                "Padrão",
                ModelCapabilities(chat=True, tools=True),
            ),
        )
    free = CatalogModel(
        ProviderModelRef("openrouter", "test/alternate:free"),
        "Opção gratuita",
        ModelCapabilities(chat=True, tools=True),
    )
    gateway.models += (free,)
    path = "/api/protected/models"
    with _model_client(protected_dashboard(gateway=gateway), proxy, token) as client:
        assert (
            client.post(path, json={"provider": "openrouter", "model": "test/next"}).status_code
            == 422
        )
        assert [item["model"] for item in client.get(path).json()["models"]] == [
            "test/alternate:free"
        ]
        assert (
            client.post(
                path, json={"provider": "openrouter", "model": "test/alternate:free"}
            ).status_code
            == 200
        )
    assert gateway.requests == []


def test_preco_contraditorio_do_padrao_gratuito_nao_libera_pagos(deployed_catalog, monkeypatch):
    from dataclasses import replace

    from kairos_providers.contracts import ProviderModelRef
    from kairos_web.protected_deployment import protected_dashboard

    _, gateway, _, _, _, proxy, token = deployed_catalog
    default = ProviderModelRef("openrouter", "test/conflict:free")
    monkeypatch.setenv("KAIROS_E14B_MODEL", default.model)
    gateway.models += (replace(gateway.models[0], ref=default),)
    path = "/api/protected/models"
    with _model_client(protected_dashboard(gateway=gateway), proxy, token) as client:
        assert client.get(path).json()["models"] == []
        for name in ("test/next", default.model):
            response = client.post(path, json={"provider": "openrouter", "model": name})
            assert response.status_code == 422
    assert gateway.requests == []


def test_falha_de_gravacao_preserva_modelo_depois_de_reiniciar(deployed_catalog):
    from contextlib import closing

    from kairos_state.connection import connect
    from kairos_web import protected_deployment

    app, gateway, _, _, _, proxy, token = deployed_catalog
    path = "/api/protected/models"
    model = {"provider": "openrouter", "model": "test/next"}
    with _model_client(app, proxy, token) as client:
        assert client.post(path, json=model).status_code == 200
        with closing(connect(protected_deployment.DATABASE)) as db:
            db.execute(
                """CREATE TRIGGER reject_model_change BEFORE UPDATE OF model ON sessions
                   BEGIN SELECT RAISE(ABORT, 'fixture rejeitou a escrita'); END"""
            )
        assert client.post(path, json={**model, "model": "test/model"}).status_code == 503
        assert client.get(path).json()["selected"]["model"] == "test/next"
    with _model_client(
        protected_deployment.protected_dashboard(gateway=gateway), proxy, token
    ) as client:
        assert client.get(path).json()["selected"]["model"] == "test/next"


@pytest.mark.parametrize(
    ("selected", "replacement"), [("test/next", "test/model"), ("test/model", "test/next")]
)
def test_modelo_que_saiu_do_catalogo_recusa_turno_sem_fallback(
    catalog_server, selected, replacement
):
    from test_web_protected_chat import _message

    from kairos_web.protected_chat import SUBPROTOCOL

    app, gateway, _, proxy, token = catalog_server
    path = "/api/protected/models"
    model = {"provider": "openrouter", "model": selected}
    with _model_client(app, proxy, token) as client:
        assert client.post(path, json=model).status_code == 200
        gateway.models = tuple(entry for entry in gateway.models if entry.ref.model != selected)
        gateway.advance_catalog_clock()
        assert client.get(path).json()["selected"] == {**model, "available": False}
        with client.websocket_connect("/ws/chat", subprotocols=[SUBPROTOCOL]) as ws:
            _message(ws)
            event = ws.receive_json()
            assert event["type"] == "turn_error"
            assert event["error_kind"] == "protected_model_unavailable"
        assert not gateway.requests
        assert client.post(path, json={**model, "model": replacement}).status_code == 200


def test_turno_recarrega_catalogo_apos_reinicio_sem_snapshot(catalog_server):
    from test_web_protected_chat import _message, _receive_until, round_for

    from kairos_providers.catalog import ModelCatalog
    from kairos_web.protected_chat import SUBPROTOCOL
    from kairos_web.protected_deployment import protected_dashboard

    app, gateway, _, proxy, token = catalog_server
    path = "/api/protected/models"
    with _model_client(app, proxy, token) as client:
        assert (
            client.post(path, json={"provider": "openrouter", "model": "test/next"}).status_code
            == 200
        )
    fresh = type(gateway)([round_for()])
    fresh.catalog = ModelCatalog()
    with (
        _model_client(protected_dashboard(gateway=fresh), proxy, token) as client,
        client.websocket_connect("/ws/chat", subprotocols=[SUBPROTOCOL]) as ws,
    ):
        _message(ws)
        frames = _receive_until(ws, "tool_approval_request")
        assert frames[0]["type"] == "turn_start"
        assert frames[0]["model"] == "test/next"
        assert client.get(path).json()["selected"]["available"]
    assert fresh.refresh_count == 1


def test_catalogo_cacheado_expira_e_chamadas_seguidas_reaproveitam_consulta(catalog_server):
    from test_web_protected_chat import _message

    from kairos_providers.contracts import CatalogOrigin
    from kairos_web.protected_chat import SUBPROTOCOL

    app, gateway, _, proxy, token = catalog_server
    gateway.catalog_source = CatalogOrigin.CACHE
    path = "/api/protected/models"
    selected = {"provider": "openrouter", "model": "test/next"}
    with _model_client(app, proxy, token) as client:
        assert client.get(path).json()["catalog_state"] == "cache"
        assert client.post(path, json=selected).status_code == 200
        assert client.get(path).json()["selected"]["available"]
        assert gateway.refresh_count == 1

        gateway.advance_catalog_clock()
        gateway.catalog_expiry = time.time() - 1
        expired = client.get(path).json()
        assert expired["catalog_state"] == "unavailable"
        assert expired["selected"] == {**selected, "available": False}
        assert expired["models"] == []
        assert client.post(path, json=selected).status_code == 503
        with client.websocket_connect("/ws/chat", subprotocols=[SUBPROTOCOL]) as ws:
            _message(ws)
            assert ws.receive_json()["error_kind"] == "protected_model_unavailable"
        assert gateway.refresh_count == 2
    assert not gateway.requests


@pytest.mark.parametrize("restart", [False, True])
def test_timeout_preserva_catalogo_valido_e_permite_tentar_novamente(catalog_server, restart):
    from contextlib import ExitStack

    from test_web_protected_chat import _message, _receive_until, round_for

    from kairos_web.protected_chat import SUBPROTOCOL
    from kairos_web.protected_deployment import protected_dashboard

    app, gateway, _, proxy, token = catalog_server
    path = "/api/protected/models"
    selected = {"provider": "openrouter", "model": "test/next"}
    with ExitStack() as stack:
        client = stack.enter_context(_model_client(app, proxy, token))
        assert client.post(path, json=selected).status_code == 200
        retry_gateway = gateway
        if restart:
            stack.close()
            retry_gateway = type(gateway)([round_for()])
            retry_gateway.has_saved_catalog = True
            trial = protected_dashboard(gateway=retry_gateway)
            client = stack.enter_context(_model_client(trial, proxy, token))
        retry_gateway.refresh_failure = TimeoutError("timeout sintético de descoberta")
        gateway.advance_catalog_clock(61)
        response = client.get(path).json()
        assert response["catalog_state"] == "cache"
        assert response["selected"] == {**selected, "available": True}
        with client.websocket_connect("/ws/chat", subprotocols=[SUBPROTOCOL]) as ws:
            _message(ws)
            assert _receive_until(ws, "tool_approval_request")[0]["model"] == "test/next"

        retry_gateway.refresh_failure = None
        gateway.advance_catalog_clock(11)
        assert client.get(path).json()["catalog_state"] == "dynamic"


def test_credencial_removida_indisponibiliza_modelo_salvo(catalog_server):
    from test_web_protected_chat import _message

    from kairos_web.protected_chat import SUBPROTOCOL

    app, gateway, _, proxy, token = catalog_server
    path = "/api/protected/models"
    model = {"provider": "openrouter", "model": "test/next"}
    with _model_client(app, proxy, token) as client:
        assert client.post(path, json=model).status_code == 200
        gateway.credentials = "not_configured"
        response = client.get(path).json()
        assert response["selected"] == {**model, "available": False}
        assert response["models"] == []
        assert client.post(path, json=model).status_code == 503
        with client.websocket_connect("/ws/chat", subprotocols=[SUBPROTOCOL]) as ws:
            _message(ws)
            assert ws.receive_json()["error_kind"] == "protected_model_unavailable"
    assert gateway.requests == []


def test_primeiro_turno_preserva_modelo_provisionado_antes_de_haver_escolha(
    deployed_catalog, catalog_server, monkeypatch
):
    from test_web_protected_chat import _message, _receive_until

    from kairos_web.protected_chat import SUBPROTOCOL
    from kairos_web.protected_deployment import protected_dashboard

    _, gateway, _, _, _, proxy, token = deployed_catalog
    monkeypatch.setenv("KAIROS_E14B_MODEL", "test/provisioned-outside-catalog")
    with (
        _model_client(protected_dashboard(gateway=gateway), proxy, token) as client,
        client.websocket_connect("/ws/chat", subprotocols=[SUBPROTOCOL]) as ws,
    ):
        _message(ws)
        _receive_until(ws, "tool_approval_request")
    assert gateway.requests[0].model.model == "test/provisioned-outside-catalog"


def test_troca_modelo_preserva_pedido_do_turno_e_exige_nova_decisao(catalog_server):
    from test_web_protected_chat import _message, _path, _receive_until, round_for

    from kairos_tools.protected_chat_create import TEMPLATE
    from kairos_web.protected_chat import SUBPROTOCOL

    app, gateway, destination, proxy, token = catalog_server
    gateway.rounds = iter((round_for(), round_for()))
    with (
        _model_client(app, proxy, token) as client,
        client.websocket_connect("/ws/chat", subprotocols=[SUBPROTOCOL]) as ws,
    ):
        _message(ws)
        first = _receive_until(ws, "tool_approval_request")[-1]
        first_path = _path(first["approval_id"])
        assert client.post(first_path + "/status", json={}).json()["state"] == "pending"
        response = client.post(
            "/api/protected/models", json={"provider": "openrouter", "model": "test/next"}
        )
        assert response.status_code == 200
        assert client.post(first_path + "/status", json={}).json()["state"] == "pending"
        assert not destination.exists()
        assert client.post(first_path, json={"decision": "allow"}).status_code == 200
        _receive_until(ws, "turn_end")
        assert client.post(first_path + "/status", json={}).json()["state"] == "succeeded"
        assert destination.read_bytes() == TEMPLATE
        destination.unlink()

        _message(ws)
        second = _receive_until(ws, "tool_approval_request")[-1]
        assert first["approval_id"] != second["approval_id"]
        assert client.post(first_path, json={"decision": "allow"}).status_code == 409
        assert not destination.exists()
        assert (
            client.post(_path(second["approval_id"]), json={"decision": "deny"}).status_code == 200
        )
        _receive_until(ws, "turn_end")
        assert not destination.exists()
    assert [request.model.model for request in gateway.requests] == ["test/model", "test/next"]
    assert gateway.requests[0].tools == gateway.requests[1].tools


@pytest.fixture
def restartable_executor(tmp_path, monkeypatch):
    from contextlib import closing

    from kairos_integration import protected_executor
    from kairos_integration.protected_channel import CatalogDestination, SocketProtectedWriter
    from kairos_state.connection import connect, initialize_schema
    from kairos_state.repositories.chat_approvals import ChatApprovalLedger
    from kairos_tools.protected_chat_create import ProtectedChatCreate

    session = "protected_" + "a" * 32
    channel = tmp_path / "ch"
    channel.mkdir()
    channel.chmod(0o2750)
    state = tmp_path / "state"
    state.mkdir()
    state.chmod(0o2770)
    database = state / "chat.db"
    database.touch()
    database.chmod(0o660)
    endpoint = channel / "executor.sock"
    for name, value in {
        "EXECUTOR_UID": os.getuid(),
        "COORDINATOR_UID": os.getuid(),
        "PROTECTED_GID": os.getgid(),
        "CHANNEL": endpoint,
        "DATABASE": database,
    }.items():
        monkeypatch.setattr(protected_executor, name, value)
    monkeypatch.delenv("KAIROS_PROTECTED_WORKSPACE_INVENTORY", raising=False)
    catalog = tmp_path / "catalog"
    catalog.mkdir(mode=0o700)
    with closing(connect(database)) as db:
        initialize_schema(db)
    ledger = ChatApprovalLedger(database)
    ledger.initialize()
    writer = ProtectedChatCreate(ledger, b"testing executor channel key" * 2)
    target = writer.observe(catalog, "note.txt")
    writer.register_catalog(session, target, "Projeto", "Catálogo")
    remote = SocketProtectedWriter(
        endpoint,
        os.getuid(),
        ledger,
        CatalogDestination(target.relative, ledger.catalog(session).generation),
    )
    return protected_executor._serve, writer, session, target, remote, endpoint


def test_executor_recupera_socket_apos_sigkill_sem_substituir_listener_vivo(restartable_executor):
    from multiprocessing import get_context

    from kairos_state.repositories.chat_approvals import ChatApprovalDenied

    serve, writer, session, target, remote, endpoint = restartable_executor
    ledger = writer.ledger
    context = get_context("fork")
    processes = []

    def start():
        process = context.Process(target=serve, args=(writer, session, target))
        process.start()
        processes.append(process)
        return process

    def wait_ready(process):
        deadline = time.monotonic() + 5
        while not remote.ready():
            assert process.is_alive(), "O executor encerrou antes de reabrir o socket"
            assert time.monotonic() < deadline, "O executor não ficou disponível no socket"
            time.sleep(0.05)

    try:
        first = start()
        wait_ready(first)
        writer.grant_catalog(session, target, expires_at=time.time() + 120)
        live_generation = ledger.scope_generation(session)
        duplicate = start()
        duplicate.join(3)
        assert duplicate.exitcode == 1
        assert remote.ready()
        assert ledger.scope_generation(session) == live_generation

        first.kill()
        first.join(3)
        assert first.exitcode == -9 and endpoint.is_socket()
        replacement = start()
        wait_ready(replacement)
        with pytest.raises(ChatApprovalDenied):
            ledger.scope_generation(session)
    finally:
        for process in processes:
            if process.is_alive():
                process.terminate()
                process.join(4)
            if process.is_alive():
                process.kill()
                process.join(2)
    assert replacement.exitcode == 0
    assert not endpoint.exists()


def test_executor_preserva_listener_legado_que_nao_usa_o_lock(restartable_executor):
    serve, writer, session, target, _, endpoint = restartable_executor
    writer.grant_catalog(session, target, expires_at=time.time() + 120)
    generation = writer.ledger.scope_generation(session)
    with socket.socket(socket.AF_UNIX) as listener:
        listener.bind(str(endpoint))
        listener.listen()
        with pytest.raises(BlockingIOError):
            serve(writer, session, target)
        assert endpoint.is_socket()
        assert writer.ledger.scope_generation(session) == generation


def test_executor_preserva_entrada_inesperada_no_lugar_do_socket(restartable_executor):
    serve, writer, session, target, _, endpoint = restartable_executor
    endpoint.write_text("controle")
    with pytest.raises(PermissionError):
        serve(writer, session, target)
    assert endpoint.read_text() == "controle"
