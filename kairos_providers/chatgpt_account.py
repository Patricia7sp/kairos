"""Conta ChatGPT da pessoa: login oficial, renovação e desconexão.

Segue o programa "Sign in with ChatGPT" para aplicativos abertos e locais: cliente
público com PKCE, sem segredo de aplicativo. Os tokens ficam só no cofre; o arquivo
de registro guarda o identificador emitido para esta conta, que não autentica nada.

As operações são síncronas de propósito. Quem chama usa ``asyncio.to_thread``: assim
uma renovação cancelada pela conversa ainda termina e grava o token novo, que é de
uso único.
"""

from __future__ import annotations

import base64
import hashlib
import json
import logging
import re
import secrets
import time
import uuid
from collections.abc import Callable, Iterator, Mapping
from contextlib import contextmanager
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any
from urllib.parse import parse_qs, urlencode, urlsplit

import httpx
import jwt

from kairos_providers.adapter_contract import ProviderError, ProviderErrorKind
from kairos_security.credentials import (
    CredentialNotFoundError,
    CredentialRef,
    PassphraseFileError,
    VaultError,
    factory,
)
from kairos_security.credentials.encrypted import InvalidMasterPasswordError
from kairos_security.credentials.io import credential_file_lock, secure_atomic_write_text
from kairos_security.credentials.profile import ProfileCredentialService

CHATGPT_PROVIDER = "chatgpt"
CHATGPT_AUTH_METHOD = "chatgpt_account"
REGISTRATION_FILENAME = "chatgpt-account.json"

_ISSUER = "https://auth.openai.com"
_AUTHORIZE_URL = f"{_ISSUER}/api/accounts/authorize"
_TOKEN_URL = f"{_ISSUER}/api/accounts/oauth/token"
_REVOKE_URL = f"{_ISSUER}/api/accounts/oauth/revoke"
_JWKS_URL = f"{_ISSUER}/.well-known/jwks.json"
_RESOURCE = "https://api.openai.com/v1"
#: A OpenAI só aceita retorno em 127.0.0.1. Nada escuta aqui: a pessoa cola o endereço.
_REDIRECT_URI = "http://127.0.0.1:47615/auth/callback"
_NEW_CLIENT = "dynamic_agent_client"
_PLAN_SCOPE = "chatgpt.tokens.use.direct"
_SCOPE = f"openid profile email offline_access resource.invoke {_PLAN_SCOPE}"
_CLIENT_ID = re.compile(r"[A-Za-z0-9_-]{1,200}")
_MAX_CALLBACK = 8192
_ATTEMPT_SECONDS = 15 * 60
_REFRESH_MARGIN = 5 * 60
_TOKEN_SECONDS = 3600
_RETRY_SECONDS = 20
_SAVE_ATTEMPTS = 3
_CREDENTIAL_FIELDS = (
    "account",
    "client_id",
    "subject",
    "access_token",
    "refresh_token",
    "expires_at",
)
#: Erros que tornam o token de renovação inútil; os demais podem ser passageiros.
_DEAD_REFRESH = frozenset(
    {
        "invalid_grant",
        "invalid_refresh_token",
        "token_expired",
        "refresh_token_expired",
        "refresh_token_invalidated",
        "refresh_token_reused",
    }
)

log = logging.getLogger(__name__)
#: Pausa após falha passageira, para não enfileirar pedidos numa OpenAI instável.
_retry_after: dict[Path, float] = {}


class ChatGPTAccountError(RuntimeError):
    """Recusa pública, sem código, token ou endereço de retorno no texto."""


class _IncompleteCredentialError(VaultError):
    """Há uma entrada no cofre, mas ela não serve para renovar a sessão."""


@contextmanager
def _vault_errors() -> Iterator[None]:
    """O cofre falha de várias formas; aqui todas significam "indisponível"."""
    try:
        yield
    except VaultError:
        raise
    except (PassphraseFileError, InvalidMasterPasswordError, OSError, ValueError):
        raise VaultError("cofre de credenciais indisponível") from None


class _TokenEndpointError(Exception):
    def __init__(self, code: str | None = None, *, temporary: bool = False) -> None:
        super().__init__(code or "indisponível")
        self.code = code
        self.temporary = temporary


@dataclass(frozen=True)
class LoginAttempt:
    """Uma tentativa em andamento; vive só na memória do servidor."""

    url: str = field(repr=False)
    state: str = field(repr=False)
    nonce: str = field(repr=False)
    verifier: str = field(repr=False)
    client_id: str
    expires_at: float


@dataclass(frozen=True)
class _Callback:
    client_id: str
    code: str = field(repr=False)


class ChatGPTAccount:
    def __init__(self, home: Path, *, clock: Callable[[], float] = time.time) -> None:
        self._home = Path(home)
        self._clock = clock

    # --- estado -----------------------------------------------------------

    def status(self) -> dict[str, Any]:
        registration = self._registration()
        try:
            state = "disconnected" if self._credential() is None else "connected"
        except _IncompleteCredentialError:
            # Continua removível pela tela, em vez de parecer um cofre bloqueado.
            state = "damaged"
        except VaultError:
            state = "locked"
        return {
            "state": state,
            "account": registration.get("email"),
            "registered": "client_id" in registration,
        }

    # --- login ------------------------------------------------------------

    def begin(self, *, new_account: bool = False) -> LoginAttempt:
        with self._lock():
            if self._credential() is not None:
                raise ChatGPTAccountError("Desconecte a conta atual antes de entrar de novo.")
            registration = self._registration()
            if not registration:
                registration = {"host_id": f"urn:uuid:{uuid.uuid4()}"}
                self._save_registration(registration)

        # Pedir outra conta não toca no registro salvo: ele só muda com a nova validada.
        client_id = _NEW_CLIENT if new_account else registration.get("client_id", _NEW_CLIENT)
        verifier = secrets.token_urlsafe(64)
        digest = hashlib.sha256(verifier.encode("ascii")).digest()
        state, nonce = secrets.token_urlsafe(32), secrets.token_urlsafe(32)
        query = {
            "client_id": client_id,
            "ext_agent_host_id": registration["host_id"],
            "response_type": "code",
            "redirect_uri": _REDIRECT_URI,
            "scope": _SCOPE,
            "resource": _RESOURCE,
            "state": state,
            "nonce": nonce,
            "code_challenge_method": "S256",
            "code_challenge": base64.urlsafe_b64encode(digest).rstrip(b"=").decode("ascii"),
        }
        if client_id == _NEW_CLIENT:
            query["agent_name_hint"] = "Kairos"
        else:
            if registration.get("email"):
                query["login_hint"] = registration["email"]
            if registration.get("needs_consent"):
                query["prompt"] = "consent"
        return LoginAttempt(
            url=f"{_AUTHORIZE_URL}?{urlencode(query)}",
            state=state,
            nonce=nonce,
            verifier=verifier,
            client_id=client_id,
            expires_at=self._clock() + _ATTEMPT_SECONDS,
        )

    def read_callback(self, attempt: LoginAttempt, address: str) -> _Callback:
        """Confere o endereço colado. Um engano aqui não gasta a tentativa."""
        if self._clock() >= attempt.expires_at:
            raise ChatGPTAccountError("Esta tentativa expirou. Comece de novo.")
        wrong = ChatGPTAccountError(
            "Este não é o endereço de retorno desta tentativa. Copie o endereço completo da "
            "página que abriu depois da autorização."
        )
        address = address.strip()
        if len(address) > _MAX_CALLBACK:
            raise wrong
        try:
            parts = urlsplit(address)
            query = parse_qs(parts.query, max_num_fields=20)
        except ValueError:
            raise wrong from None
        if f"{parts.scheme}://{parts.netloc}{parts.path}" != _REDIRECT_URI or any(
            len(values) != 1 for values in query.values()
        ):
            raise wrong
        values = {key: entries[0] for key, entries in query.items()}
        if (
            not secrets.compare_digest(values.get("state", "").encode(), attempt.state.encode())
            or values.get("iss", _ISSUER) != _ISSUER
        ):
            raise wrong
        if "error" in values:
            raise ChatGPTAccountError("A autorização não foi concedida na página da OpenAI.")
        client_id = values.get("client_id", attempt.client_id)
        if attempt.client_id not in (_NEW_CLIENT, client_id):
            raise ChatGPTAccountError("A OpenAI devolveu outro registro. Comece de novo.")
        if client_id == _NEW_CLIENT or not _CLIENT_ID.fullmatch(client_id):
            raise ChatGPTAccountError("O registro na OpenAI não foi concluído. Comece de novo.")
        if not values.get("code"):
            raise wrong
        return _Callback(client_id, values["code"])

    def complete(self, attempt: LoginAttempt, callback: _Callback) -> None:
        """Troca o código por tokens, valida a identidade e guarda no cofre."""
        with self._lock():
            if self._credential() is not None:
                raise ChatGPTAccountError("Desconecte a conta atual antes de entrar de novo.")
            try:
                tokens = self._token_request(
                    {
                        "grant_type": "authorization_code",
                        "client_id": callback.client_id,
                        "code": callback.code,
                        "code_verifier": attempt.verifier,
                        "redirect_uri": _REDIRECT_URI,
                        "resource": _RESOURCE,
                    }
                )
            except _TokenEndpointError as exc:
                raise ChatGPTAccountError(
                    "A OpenAI está indisponível agora. Comece de novo em instantes."
                    if exc.temporary
                    else "A OpenAI recusou o código de autorização. Comece de novo."
                ) from None
            try:
                self._store_login(attempt, callback, tokens)
            except BaseException:
                self._revoke(tokens.get("refresh_token"), callback.client_id)
                raise

    def _store_login(
        self, attempt: LoginAttempt, callback: _Callback, tokens: Mapping[str, Any]
    ) -> None:
        subject, email = self._identity(tokens.get("id_token"), callback.client_id, attempt.nonce)
        registration = self._registration()
        if attempt.client_id != _NEW_CLIENT and (
            registration.get("client_id") != attempt.client_id
            or registration.get("subject") != subject
        ):
            raise ChatGPTAccountError("A conta autorizada não é a que estava registrada aqui.")
        granted = _PLAN_SCOPE in str(tokens.get("scope", "")).split()
        updated = {
            "host_id": registration["host_id"],
            "client_id": callback.client_id,
            "subject": subject,
            **({"email": email} if email else {}),
            **({} if granted else {"needs_consent": True}),
        }
        self._save_registration(updated)
        if not granted:
            raise ChatGPTAccountError(
                "A conta entrou, mas sem permissão para usar o plano do ChatGPT. "
                "Comece de novo e autorize o uso do plano."
            )
        if not _text(tokens.get("refresh_token")):
            raise ChatGPTAccountError("A OpenAI não concedeu acesso contínuo. Comece de novo.")
        self._save_credential(
            {
                "account": email or subject,
                "client_id": callback.client_id,
                "subject": subject,
                "access_token": tokens["access_token"],
                "refresh_token": tokens["refresh_token"],
                "expires_at": self._expiry(tokens),
            }
        )

    def _identity(self, id_token: object, client_id: str, nonce: str) -> tuple[str, str | None]:
        failure = ChatGPTAccountError("Não foi possível confirmar a identidade da conta.")
        if not _text(id_token):
            raise failure
        try:
            with self._client() as client:
                response = client.get(_JWKS_URL)
            response.raise_for_status()
            keys = jwt.PyJWKSet.from_dict(response.json())
            key = keys[jwt.get_unverified_header(id_token)["kid"]]
            claims = jwt.decode(
                id_token,
                key.key,
                algorithms=["RS256"],
                audience=client_id,
                issuer=_ISSUER,
                leeway=60,
                options={"require": ["exp", "iat", "iss", "aud", "sub", "nonce"]},
            )
        except (httpx.HTTPError, jwt.PyJWTError, KeyError, TypeError, ValueError):
            raise failure from None
        if not secrets.compare_digest(str(claims["nonce"]).encode(), nonce.encode()):
            raise failure
        email = claims.get("email")
        return claims["sub"], email if _text(email) else None

    # --- uso --------------------------------------------------------------

    def access_token(self, client_id: str) -> str:
        """Token válido da mesma conta com que o turno começou."""
        discarded: list[str] = []
        try:
            values = self._same_account(client_id)
            if self._remaining(values) > _REFRESH_MARGIN:
                return values["access_token"]
            with self._lock():
                values = self._same_account(client_id)
                if self._remaining(values) > _REFRESH_MARGIN:
                    return values["access_token"]
                return self._refresh(values, discarded)
        except VaultError:
            log.warning("chatgpt_account_vault_unavailable")
            raise ProviderError(ProviderErrorKind.AUTH, retryable=False) from None
        finally:
            # Só depois de soltar os locks: a rede não pode segurar os outros processos.
            for token in discarded:
                self._revoke(token, client_id)

    def _refresh(self, values: dict[str, str], discarded: list[str]) -> str:
        if self._clock() < _retry_after.get(self._home, 0.0):
            return self._still_valid(values, temporary=True)
        # O token de renovação é de uso único: só gasta se o cofre aceita gravação agora.
        if not self._replace(values, values):
            raise ProviderError(ProviderErrorKind.AUTH, retryable=False)
        try:
            tokens = self._token_request(
                {
                    "grant_type": "refresh_token",
                    "client_id": values["client_id"],
                    "refresh_token": values["refresh_token"],
                    "resource": _RESOURCE,
                }
            )
        except _TokenEndpointError as exc:
            if exc.code in _DEAD_REFRESH:
                log.warning("chatgpt_account_session_ended")
                self._replace(values, None)
                raise ProviderError(ProviderErrorKind.AUTH, retryable=False) from None
            _retry_after[self._home] = self._clock() + _RETRY_SECONDS
            return self._still_valid(values, temporary=exc.temporary)
        renewed = tokens.get("refresh_token")
        replacement = {
            **values,
            "access_token": tokens["access_token"],
            "refresh_token": renewed if _text(renewed) else values["refresh_token"],
            "expires_at": self._expiry(tokens),
        }
        if "scope" in tokens and _PLAN_SCOPE not in str(tokens["scope"]).split():
            self._replace(values, None)
            discarded.append(replacement["refresh_token"])
            raise ProviderError(ProviderErrorKind.AUTH, retryable=False)
        # Um logout durante a chamada vence: o par novo é encerrado, não gravado.
        if not self._save_renewed(values, replacement):
            discarded.append(replacement["refresh_token"])
            raise ProviderError(ProviderErrorKind.AUTH, retryable=False)
        return replacement["access_token"]

    def _save_renewed(self, values: dict[str, str], replacement: dict[str, str]) -> bool:
        for attempt in range(_SAVE_ATTEMPTS):
            try:
                return self._replace(values, replacement)
            except VaultError:
                if attempt + 1 == _SAVE_ATTEMPTS:
                    raise
                time.sleep(0.2)
        return False

    def _still_valid(self, values: dict[str, str], *, temporary: bool) -> str:
        if self._remaining(values) > 0:
            return values["access_token"]
        kind = ProviderErrorKind.NETWORK if temporary else ProviderErrorKind.AUTH
        raise ProviderError(kind, retryable=temporary)

    def disconnect(self) -> bool | None:
        """Apaga os tokens daqui; devolve se a OpenAI confirmou, ou None se não havia conta."""
        with self._lock():
            try:
                values = self._credential()
            except _IncompleteCredentialError:
                with _vault_errors():
                    ProfileCredentialService(self._home).remove_primary(CHATGPT_PROVIDER)
                return False
            if values is None:
                return None
            revoked = self._revoke(values["refresh_token"], values["client_id"])
            self._replace(values, None)
            return revoked

    # --- armazenamento ----------------------------------------------------

    def _lock(self):
        return credential_file_lock(self._home / "chatgpt-session")

    def _credential(self) -> dict[str, str] | None:
        with _vault_errors():
            try:
                vault = factory.build_credential_service(self._home)
                values = vault.get(CredentialRef(CHATGPT_PROVIDER, "primary")).reveal()
            except CredentialNotFoundError:
                return None
        if any(not values.get(key) for key in _CREDENTIAL_FIELDS):
            raise _IncompleteCredentialError("credencial da conta ChatGPT incompleta")
        return values

    def _same_account(self, client_id: str) -> dict[str, str]:
        values = self._credential()
        if values is None or not client_id or values["client_id"] != client_id:
            raise ProviderError(ProviderErrorKind.AUTH, retryable=False)
        return values

    def _remaining(self, values: Mapping[str, str]) -> float:
        try:
            return float(values["expires_at"]) - self._clock()
        except ValueError:
            return 0.0

    def _expiry(self, tokens: Mapping[str, Any]) -> str:
        """Prazo ilegível não invalida o token: vale a duração documentada, de uma hora."""
        try:
            seconds = float(tokens.get("expires_in", _TOKEN_SECONDS))
        except (TypeError, ValueError):
            seconds = _TOKEN_SECONDS
        if not 0 < seconds <= 86400:
            seconds = _TOKEN_SECONDS
        return str(int(self._clock() + seconds))

    def _save_credential(self, values: Mapping[str, str]) -> None:
        with _vault_errors():
            ProfileCredentialService(self._home).save_primary(
                CHATGPT_PROVIDER,
                # `account` vem primeiro: é o identificador que o cofre mostra mascarado.
                {key: values[key] for key in _CREDENTIAL_FIELDS},
                auth_method=CHATGPT_AUTH_METHOD,
            )

    def _replace(self, expected: Mapping[str, str], new: Mapping[str, str] | None) -> bool:
        """Troca ou apaga a credencial, se ela ainda for a esperada."""
        with _vault_errors(), credential_file_lock(self._home / "auth.json"):
            current = self._credential()
            if current is None or current["refresh_token"] != expected["refresh_token"]:
                return False
            if new is None:
                ProfileCredentialService(self._home).remove_primary(CHATGPT_PROVIDER)
            else:
                self._save_credential(new)
            return True

    def _registration(self) -> dict[str, Any]:
        try:
            data = json.loads((self._home / REGISTRATION_FILENAME).read_text(encoding="utf-8"))
        except FileNotFoundError:
            return {}
        except (OSError, ValueError):
            raise ChatGPTAccountError("O registro da conta ChatGPT está ilegível.") from None
        if not isinstance(data, dict) or not _text(data.get("host_id")):
            raise ChatGPTAccountError("O registro da conta ChatGPT está ilegível.")
        return data

    def _save_registration(self, registration: Mapping[str, Any]) -> None:
        secure_atomic_write_text(
            self._home / REGISTRATION_FILENAME, json.dumps(registration, ensure_ascii=False)
        )

    # --- rede -------------------------------------------------------------

    def _client(self) -> httpx.Client:
        return httpx.Client(timeout=20.0, follow_redirects=False)

    def _token_request(self, form: Mapping[str, str]) -> dict[str, Any]:
        try:
            with self._client() as client:
                response = client.post(_TOKEN_URL, data=dict(form))
        except httpx.HTTPError:
            raise _TokenEndpointError(temporary=True) from None
        try:
            document = response.json()
        except ValueError:
            document = None
        if response.status_code != 200:
            temporary = response.status_code >= 500 or response.status_code in {408, 429}
            raise _TokenEndpointError(_error_code(document), temporary=temporary)
        if (
            not isinstance(document, dict)
            or not _text(document.get("access_token"))
            or str(document.get("token_type", "Bearer")).casefold() != "bearer"
        ):
            raise _TokenEndpointError()
        return document

    def _revoke(self, refresh_token: object, client_id: str) -> bool:
        if not _text(refresh_token):
            return False
        form = {
            "token": refresh_token,
            "token_type_hint": "refresh_token",
            "client_id": client_id,
        }
        for _ in range(2):
            try:
                with self._client() as client:
                    response = client.post(_REVOKE_URL, data=form)
            except httpx.HTTPError:
                continue
            if response.status_code < 500:
                return response.status_code == 200
        return False


def _text(value: object) -> bool:
    return isinstance(value, str) and bool(value.strip())


def _error_code(document: object) -> str | None:
    error = document.get("error") if isinstance(document, dict) else None
    code = error.get("code") if isinstance(error, dict) else error
    return code if isinstance(code, str) else None
