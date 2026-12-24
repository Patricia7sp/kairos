"""Conta ChatGPT: login, renovação e desconexão contra uma OpenAI simulada."""

import asyncio
import base64
import hashlib
import json
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from urllib.parse import parse_qs, urlencode, urlsplit

import httpx
import jwt
import pytest
from cryptography.hazmat.primitives.asymmetric import rsa
from fastapi.testclient import TestClient

from kairos_cli.main import main
from kairos_providers import (
    AdapterRequest,
    CanonicalMessage,
    ContentPart,
    ProviderError,
    ProviderErrorKind,
    ProviderModelRef,
    chatgpt_account,
)
from kairos_providers.chatgpt_account import ChatGPTAccount, ChatGPTAccountError
from kairos_providers.composition import build_provider_gateway
from kairos_security.credentials.profile import ProfileCredentialService
from kairos_web.server import SESSION_TOKEN, TOKEN_HEADER, app

AUTH = "https://auth.openai.com"
RESOURCE = "https://api.openai.com/v1"
PLAN = "chatgpt.tokens.use.direct"
CLIENT = "oaiapp_teste"
KEY = rsa.generate_private_key(public_exponent=65537, key_size=2048)
OTHER_KEY = rsa.generate_private_key(public_exponent=65537, key_size=2048)


class FakeOpenAI:
    def __init__(self):
        self.subject = "user-1"
        self.scope = f"openid email offline_access {PLAN}"
        self.claims = {}
        self.signing_key = KEY
        self.refresh_error = None
        self.on_refresh = lambda: None
        self.revoke_status = 200
        self.expires_in = 3600
        self.challenge = self.nonce = None
        self.serial = 0
        self.refreshes = []
        self.revoked = []
        self.inference = []
        self.reply = None

    def authorize(self, url, **extra):
        """A pessoa autoriza no navegador; devolve o endereço que ela vai colar."""
        query = {key: values[0] for key, values in parse_qs(urlsplit(url).query).items()}
        assert urlsplit(url)._replace(query="").geturl() == f"{AUTH}/api/accounts/authorize"
        assert query["response_type"] == "code"
        assert query["code_challenge_method"] == "S256"
        assert query["resource"] == RESOURCE
        assert query["ext_agent_host_id"].startswith("urn:uuid:")
        assert set(query["scope"].split()) == {
            "openid",
            "profile",
            "email",
            "offline_access",
            "resource.invoke",
            PLAN,
        }
        self.query, self.nonce = query, query["nonce"]
        self.challenge = query["code_challenge"]
        values = {"code": "codigo-secreto", "state": query["state"], "client_id": CLIENT, **extra}
        return f"{query['redirect_uri']}?{urlencode(values)}"

    def _tokens(self):
        self.serial += 1
        return {
            "access_token": f"acesso-{self.serial}",
            "refresh_token": f"renovacao-{self.serial}",
            "token_type": "Bearer",
            "expires_in": self.expires_in,
            "scope": self.scope,
        }

    def handle(self, request):
        path = request.url.path
        if path.endswith("jwks.json"):
            key = json.loads(jwt.algorithms.RSAAlgorithm.to_jwk(KEY.public_key()))
            return httpx.Response(200, json={"keys": [{**key, "kid": "k1", "use": "sig"}]})
        if path == "/v1/models":
            return httpx.Response(
                200,
                json={
                    "models": [
                        {"slug": "gpt-6.1-sol", "display_name": "GPT-6.1", "visibility": "list"},
                        {"slug": "interno", "display_name": "x", "visibility": "hide"},
                    ]
                },
            )
        if path == "/v1/responses":
            self.inference.append((request.headers["authorization"], json.loads(request.content)))
            return self.reply
        form = {key: values[0] for key, values in parse_qs(request.content.decode()).items()}
        assert form["client_id"] == CLIENT
        if str(request.url) == f"{AUTH}/api/accounts/oauth/revoke":
            assert {"token", "token_type_hint", "client_id"} == set(form)
            self.revoked.append(form["token"])
            return httpx.Response(self.revoke_status)
        assert str(request.url) == f"{AUTH}/api/accounts/oauth/token"
        assert form["resource"] == RESOURCE
        if form["grant_type"] == "refresh_token":
            self.refreshes.append(form["refresh_token"])
            self.on_refresh()
            return self.refresh_error or httpx.Response(200, json=self._tokens())
        assert form["grant_type"] == "authorization_code"
        assert form["code"] == "codigo-secreto"
        assert form["redirect_uri"] == self.query["redirect_uri"]
        digest = hashlib.sha256(form["code_verifier"].encode()).digest()
        assert base64.urlsafe_b64encode(digest).rstrip(b"=").decode() == self.challenge
        now = int(time.time())
        claims = {
            "iss": "https://auth.openai.com",
            "aud": CLIENT,
            "sub": self.subject,
            "email": "pessoa@example.com",
            "iat": now,
            "exp": now + 600,
            "nonce": self.nonce,
            **self.claims,
        }
        token = jwt.encode(claims, self.signing_key, algorithm="RS256", headers={"kid": "k1"})
        return httpx.Response(200, json={**self._tokens(), "id_token": token})


@pytest.fixture
def home(tmp_path, monkeypatch):
    passphrase = tmp_path / "passphrase"
    passphrase.write_text("test-passphrase")
    passphrase.chmod(0o600)
    monkeypatch.setenv("KAIROS_HOME", str(tmp_path))
    monkeypatch.setenv("KAIROS_DISABLE_KEYRING", "1")
    monkeypatch.setenv("KAIROS_VAULT_PASSPHRASE_FILE", str(passphrase))
    return tmp_path


@pytest.fixture
def openai(monkeypatch):
    fake = FakeOpenAI()
    monkeypatch.setattr(
        ChatGPTAccount,
        "_client",
        lambda _self: httpx.Client(transport=httpx.MockTransport(fake.handle)),
    )
    return fake


@pytest.fixture(autouse=True)
def sem_pausa_herdada():
    chatgpt_account._retry_after.clear()


def connect(home, fake, **kwargs):
    account = ChatGPTAccount(home)
    attempt = account.begin(**kwargs)
    account.complete(attempt, account.read_callback(attempt, fake.authorize(attempt.url)))
    return account


def later(home, seconds):
    return ChatGPTAccount(home, clock=lambda: time.time() + seconds)


def test_conecta_e_guarda_os_tokens_so_no_cofre(home, openai):
    account = connect(home, openai)
    assert account.status() == {
        "state": "connected",
        "account": "pessoa@example.com",
        "registered": True,
    }
    assert account.access_token(CLIENT) == "acesso-1"
    assert openai.query["client_id"] == "dynamic_agent_client"
    assert openai.query["agent_name_hint"] == "Kairos"
    for path in home.rglob("*"):
        if path.is_file():
            content = path.read_bytes()
            assert b"acesso-1" not in content
            assert b"renovacao-1" not in content
    assert (home / "chatgpt-account.json").stat().st_mode & 0o077 == 0


@pytest.mark.parametrize(
    "change",
    [
        lambda url: url.replace("state=", "state=x"),
        lambda url: url.replace("127.0.0.1", "localhost"),
        lambda url: url.replace("/auth/callback", "/callback"),
        lambda url: url.replace("127.0.0.1", "127.0.0.1@evil.example"),
        lambda url: url + "&code=outro",
        lambda url: url + "&iss=https%3A%2F%2Fevil.example",
        lambda url: url.split("?")[0],
        lambda url: "",
    ],
)
def test_endereco_errado_e_recusado_sem_gastar_a_tentativa(home, openai, change):
    account = ChatGPTAccount(home)
    attempt = account.begin()
    address = openai.authorize(attempt.url)
    with pytest.raises(ChatGPTAccountError) as refused:
        account.read_callback(attempt, change(address))
    assert "codigo-secreto" not in str(refused.value)
    assert account.read_callback(attempt, address).client_id == CLIENT


def test_tentativa_expira_e_recusa_da_pessoa_encerra(home, openai):
    account = ChatGPTAccount(home)
    attempt = account.begin()
    denied = openai.authorize(attempt.url, error="access_denied")
    with pytest.raises(ChatGPTAccountError, match="não foi concedida"):
        account.read_callback(attempt, denied)
    with pytest.raises(ChatGPTAccountError, match="expirou"):
        later(home, 901).read_callback(attempt, openai.authorize(attempt.url))


@pytest.mark.parametrize(
    "claims",
    [
        {"aud": "oaiapp_outro"},
        {"iss": "https://evil.example"},
        {"nonce": "outro"},
        {"exp": 1},
        {"sub": None},
        "assinatura",
    ],
)
def test_identidade_invalida_nao_conecta_e_encerra_a_sessao(home, openai, claims):
    if claims == "assinatura":
        openai.signing_key = OTHER_KEY
    else:
        openai.claims = claims
    with pytest.raises(ChatGPTAccountError, match="identidade"):
        connect(home, openai)
    assert ChatGPTAccount(home).status()["state"] == "disconnected"
    assert openai.revoked == ["renovacao-1"]


def test_sem_permissao_do_plano_nao_conecta_e_pede_consentimento_depois(home, openai):
    openai.scope = "openid email offline_access"
    with pytest.raises(ChatGPTAccountError, match="sem permissão"):
        connect(home, openai)
    assert ChatGPTAccount(home).status()["state"] == "disconnected"
    openai.scope += f" {PLAN}"
    account = connect(home, openai)
    assert openai.query["client_id"] == CLIENT
    assert openai.query["prompt"] == "consent"
    assert account.status()["state"] == "connected"


def test_reentrada_exige_a_mesma_conta_e_outra_conta_e_escolha_explicita(home, openai):
    assert connect(home, openai).disconnect() is True
    openai.subject = "user-2"
    with pytest.raises(ChatGPTAccountError, match="não é a que estava registrada"):
        connect(home, openai)
    assert openai.query["login_hint"] == "pessoa@example.com"
    first_host = openai.query["ext_agent_host_id"]
    assert connect(home, openai, new_account=True).status()["state"] == "connected"
    assert openai.query["client_id"] == "dynamic_agent_client"
    assert openai.query["ext_agent_host_id"] == first_host


def test_conta_conectada_nao_e_substituida_por_outra_entrada(home, openai):
    account = ChatGPTAccount(home)
    stale = account.begin()
    address = openai.authorize(stale.url)
    connect(home, openai)
    with pytest.raises(ChatGPTAccountError, match="Desconecte"):
        account.begin()
    with pytest.raises(ChatGPTAccountError, match="Desconecte"):
        account.complete(stale, account.read_callback(stale, address))


def test_pedidos_simultaneos_renovam_uma_unica_vez(home, openai):
    connect(home, openai)
    barrier = threading.Barrier(4)

    def token(_):
        account = later(home, 3500)
        barrier.wait()
        return account.access_token(CLIENT)

    with ThreadPoolExecutor(4) as pool:
        assert set(pool.map(token, range(4))) == {"acesso-2"}
    assert openai.refreshes == ["renovacao-1"]


def test_falha_passageira_preserva_a_conta(home, openai):
    connect(home, openai)
    openai.refresh_error = httpx.Response(503)
    assert later(home, 3500).access_token(CLIENT) == "acesso-1"
    with pytest.raises(ProviderError) as failure:
        later(home, 3700).access_token(CLIENT)
    assert failure.value.kind is ProviderErrorKind.NETWORK
    assert ChatGPTAccount(home).status()["state"] == "connected"


@pytest.mark.parametrize("body", [{"error": "invalid_grant"}, {"error": {"code": "token_expired"}}])
def test_sessao_encerrada_na_openai_pede_nova_entrada(home, openai, body):
    connect(home, openai)
    openai.refresh_error = httpx.Response(400, json=body)
    with pytest.raises(ProviderError) as failure:
        later(home, 3500).access_token(CLIENT)
    assert failure.value.kind is ProviderErrorKind.AUTH
    assert ChatGPTAccount(home).status() == {
        "state": "disconnected",
        "account": "pessoa@example.com",
        "registered": True,
    }


def test_logout_durante_a_renovacao_nao_ressuscita_a_conta(home, openai):
    connect(home, openai)
    openai.on_refresh = lambda: ProfileCredentialService(home).logout("chatgpt")
    with pytest.raises(ProviderError):
        later(home, 3500).access_token(CLIENT)
    assert ChatGPTAccount(home).status()["state"] == "disconnected"
    assert openai.revoked == ["renovacao-2"]


def test_desistir_de_usar_outra_conta_preserva_o_registro(home, openai):
    account = connect(home, openai)
    account.disconnect()
    account.begin(new_account=True)
    assert account.status()["account"] == "pessoa@example.com"
    assert connect(home, openai).status()["state"] == "connected"
    assert openai.query["client_id"] == CLIENT


def test_cofre_sem_gravacao_nao_gasta_o_token_de_uso_unico(home, openai, monkeypatch):
    connect(home, openai)

    def full(*_args, **_kwargs):
        raise OSError("disco cheio")

    with monkeypatch.context() as patch:
        patch.setattr(ProfileCredentialService, "save_primary", full)
        with pytest.raises(ProviderError):
            later(home, 3500).access_token(CLIENT)
    assert openai.refreshes == []
    assert later(home, 3500).access_token(CLIENT) == "acesso-2"


def test_falha_momentanea_ao_gravar_nao_perde_o_token_novo(home, openai, monkeypatch):
    connect(home, openai)
    save = ProfileCredentialService.save_primary
    calls = []

    def flaky(self, *args, **kwargs):
        calls.append(1)
        if len(calls) == 2:
            raise OSError("momentânea")
        return save(self, *args, **kwargs)

    monkeypatch.setattr(ProfileCredentialService, "save_primary", flaky)
    assert later(home, 3500).access_token(CLIENT) == "acesso-2"
    assert later(home, 3500).access_token(CLIENT) == "acesso-2"
    assert openai.refreshes == ["renovacao-1"]


@pytest.mark.parametrize("value", ["3600", None, "logo", -1])
def test_prazo_fora_do_formato_nao_descarta_o_token_novo(home, openai, value):
    connect(home, openai)
    openai.expires_in = value
    assert later(home, 3500).access_token(CLIENT) == "acesso-2"
    assert later(home, 3600).access_token(CLIENT) == "acesso-2"


def test_openai_instavel_nao_recebe_um_pedido_por_mensagem(home, openai):
    connect(home, openai)
    openai.refresh_error = httpx.Response(503)
    for _ in range(3):
        assert later(home, 3500).access_token(CLIENT) == "acesso-1"
    assert len(openai.refreshes) == 1
    openai.refresh_error = None
    assert later(home, 3530).access_token(CLIENT) == "acesso-2"


def test_plano_retirado_na_renovacao_encerra_a_sessao(home, openai):
    connect(home, openai)
    openai.scope = "openid"
    with pytest.raises(ProviderError):
        later(home, 3500).access_token(CLIENT)
    assert ChatGPTAccount(home).status()["state"] == "disconnected"
    assert openai.revoked == ["renovacao-2"]


def test_cofre_ilegivel_e_credencial_incompleta_tem_estado_proprio(home, openai):
    account = connect(home, openai)
    ProfileCredentialService(home).save_primary("chatgpt", {"client_id": CLIENT})
    assert account.status()["state"] == "damaged"
    assert account.disconnect() is False
    assert account.status()["state"] == "disconnected"
    connect(home, openai)
    (home / "passphrase").chmod(0o644)
    assert account.status()["state"] == "locked"
    with pytest.raises(ProviderError):
        account.access_token(CLIENT)


@pytest.mark.parametrize("status", [200, 503])
def test_logout_da_cli_encerra_na_openai_ou_avisa(home, openai, capsys, status):
    connect(home, openai)
    openai.revoke_status = status
    assert main(["logout", "--provider", "chatgpt"]) == 0
    assert set(openai.revoked) == {"renovacao-1"}
    assert ("não confirmou" in capsys.readouterr().err) is (status == 503)
    assert ChatGPTAccount(home).status()["state"] == "disconnected"


def test_turno_iniciado_com_uma_conta_nao_continua_com_outra(home, openai):
    account = connect(home, openai)
    with pytest.raises(ProviderError) as failure:
        account.access_token("oaiapp_anterior")
    assert failure.value.kind is ProviderErrorKind.AUTH


def request_with_tool():
    def text(role, value):
        return CanonicalMessage(role=role, content=(ContentPart(kind="text", value=value),))

    return AdapterRequest(
        model=ProviderModelRef("chatgpt", "gpt-6.1-sol"),
        messages=(text("system", "Você é o Kairos."), text("user", "Olá")),
        tools=({"type": "function", "function": {"name": "hora", "parameters": {}}},),
        parameters={"temperature": 0.2, "max_tokens": 10, "reasoning_effort": "low"},
    )


def run_turn(home, fake, request=None):
    async def turn():
        gateway = build_provider_gateway(
            home,
            client_factory=lambda: httpx.AsyncClient(transport=httpx.MockTransport(fake.handle)),
        )
        async with gateway:
            catalog = await gateway.refresh("chatgpt")
            prepared = gateway.prepare(ProviderModelRef("chatgpt", "gpt-6.1-sol"))
            stream = prepared.create_adapter().stream(request or request_with_tool())
            return catalog.models, prepared, [event async for event in stream]

    return asyncio.run(turn())


def test_turno_usa_o_plano_com_o_formato_aceito_pela_rota(home, openai):
    connect(home, openai)
    done = {"type": "response.completed", "response": {"status": "completed"}}
    openai.reply = httpx.Response(200, content=f"data: {json.dumps(done)}\n\n".encode())
    models, prepared, events = run_turn(home, openai)
    assert [model.ref.model for model in models] == ["gpt-6.1-sol"]
    assert prepared.billing.mode == "subscription"
    assert "acesso-1" not in str(dict(prepared._adapter_kwargs))
    assert events[-1].kind == "finish"
    authorization, body = openai.inference[0]
    assert authorization == "Bearer acesso-1"
    assert body == {
        "model": "gpt-6.1-sol",
        "input": [
            {
                "type": "additional_tools",
                "role": "developer",
                "tools": [{"type": "function", "name": "hora", "parameters": {}}],
            },
            {
                "role": "developer",
                "content": [{"type": "input_text", "text": "Você é o Kairos."}],
            },
            {"role": "user", "content": [{"type": "input_text", "text": "Olá"}]},
        ],
        "stream": True,
        "store": False,
        "reasoning": {"effort": "low"},
    }


@pytest.mark.parametrize(
    ("status", "body", "kind"),
    [
        (429, "subscription_sharing_usage_limit_exceeded", ProviderErrorKind.PLAN_LIMIT),
        (403, "subscription_sharing_user_not_eligible", ProviderErrorKind.PLAN_UNAVAILABLE),
        (503, "subscription_sharing_usage_unavailable", ProviderErrorKind.NETWORK),
        (403, None, ProviderErrorKind.PLAN_UNAVAILABLE),
        (401, None, ProviderErrorKind.AUTH),
        (200, "subscription_sharing_usage_limit_exceeded", ProviderErrorKind.PLAN_LIMIT),
    ],
)
def test_limite_do_plano_e_conta_nao_elegivel_tem_causa_propria(home, openai, status, body, kind):
    connect(home, openai)
    payload = {"error": {"code": body}} if body else {"detail": "texto livre"}
    openai.reply = httpx.Response(status, json=payload)
    if status == 200:
        failed = {"type": "response.failed", "response": payload}
        openai.reply = httpx.Response(200, content=f"data: {json.dumps(failed)}\n\n".encode())
    with pytest.raises(ProviderError) as failure:
        run_turn(home, openai)
    assert failure.value.kind is kind


@pytest.fixture
def web(home, app_state_patcher):
    app_state_patcher.set(app.state, "kairos_home", home)
    app_state_patcher.set(app.state, "chatgpt_login", None)
    return TestClient(app, headers={TOKEN_HEADER: SESSION_TOKEN})


ACCOUNT = "/api/providers/chatgpt/account"


def test_web_conecta_e_desconecta_sem_devolver_tokens(web, openai):
    url = web.post(f"{ACCOUNT}/login", json={}).json()["authorization_url"]
    address = openai.authorize(url)
    assert web.post(f"{ACCOUNT}/complete", json={"address": "http://x"}).status_code == 409
    done = web.post(f"{ACCOUNT}/complete", json={"address": address})
    assert done.json()["state"] == "connected"
    again = web.post(f"{ACCOUNT}/complete", json={"address": address})
    assert again.status_code == 409
    listed = web.get("/api/providers")
    entry = next(item for item in listed.json()["providers"] if item["id"] == "chatgpt")
    assert entry["configured"] is True
    vault = web.get("/api/providers/vault-status")
    for response in (done, again, listed, vault, web.get(ACCOUNT)):
        assert "acesso-1" not in response.text
        assert "renovacao-1" not in response.text
    assert web.delete("/api/providers/chatgpt/credentials").status_code == 409
    gone = web.delete(ACCOUNT)
    assert gone.json()["revoked"] is True
    assert gone.json()["state"] == "disconnected"
    assert openai.revoked == ["renovacao-1"]


def test_web_nao_aceita_token_colado_como_se_fosse_chave(web):
    for method in ("api_key", "chatgpt_account"):
        response = web.post(
            "/api/providers/chatgpt/credentials", json={"secret": "x", "auth_method": method}
        )
        assert response.status_code == 422


def test_web_exige_autenticacao(home, app_state_patcher):
    app_state_patcher.set(app.state, "kairos_home", home)
    anonymous = TestClient(app)
    assert anonymous.get(ACCOUNT).status_code == 401
    assert anonymous.post(f"{ACCOUNT}/login", json={}).status_code == 401
    assert anonymous.delete(ACCOUNT).status_code == 401
