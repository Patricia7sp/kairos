"""Login por código e sessões do painel sobre `kairos_security.web_identity`.

O token de acesso continua valendo ao lado do código: é o que CLI e integrações
usam, e o caminho de volta quando o e-mail não chega.
"""

from __future__ import annotations

import asyncio
import logging
import sqlite3
from pathlib import Path

from fastapi import APIRouter, BackgroundTasks, Request, Response
from fastapi.responses import JSONResponse
from pydantic import BaseModel, ConfigDict, Field

from kairos_security.web_identity import (
    IdentityStore,
    InvalidUser,
    LoginPolicy,
    TooManyRequests,
    WebUser,
)

__all__ = ["close_session", "code_login_available", "router", "session_user"]

logger = logging.getLogger(__name__)
router = APIRouter()
_NO_STORE = {"Cache-Control": "no-store"}
#: Banco preso, ilegível ou corrompido, ou chave inválida.
_STORE_ERRORS = (OSError, sqlite3.Error, RuntimeError)


def _home(app) -> Path:
    from kairos_web.server import _application_home

    return _application_home(app)


def session_user(app, credential: str | None) -> WebUser | None:
    """Banco de identidade quebrado nega a sessão, sem erro: o token precisa seguir entrando."""
    try:
        return IdentityStore(_home(app)).session_user(credential)
    except _STORE_ERRORS as error:
        logger.error("identity_store_unavailable error_type=%s", type(error).__name__)
        return None


def close_session(app, credential: str) -> bool:
    """`False` quando o banco não confirmou o fim da sessão, que pode continuar valendo."""
    try:
        IdentityStore(_home(app)).logout(credential)
    except _STORE_ERRORS as error:
        logger.error("session_not_revoked error_type=%s", type(error).__name__)
        return False
    return True


def _email_adapter(home: Path):
    from kairos_gateway.adapters import build_platform_adapters

    return build_platform_adapters(home).get("email")


def code_login_available(app) -> bool:
    """Só oferece o código quando há a quem enviar e por onde enviar."""
    home = _home(app)
    try:
        return IdentityStore(home).active_user() is not None and _email_adapter(home) is not None
    except Exception as error:  # noqa: BLE001
        # DELIBERADO: cofre, configuração ou banco ilegível não pode derrubar a tela de
        # entrada, que ainda aceita o token. A mensagem pode citar segredos.
        logger.warning("login_code_unavailable error_type=%s", type(error).__name__)
        return False


def _deliver(home: Path, email: str, code: str, minutes: int) -> None:
    """Roda depois da resposta: a demora do SMTP denunciaria que o e-mail existe."""
    text = (
        f"Seu código de acesso ao Kairos é {code}.\n\n"
        f"Ele vale por {minutes} minutos e só pode ser usado uma vez.\n"
        "Se não foi você quem pediu, ignore esta mensagem.\n"
    )
    try:
        adapter = _email_adapter(home)
        result = adapter.send(f"email:{email}", text) if adapter else None
        failure = "canal_indisponivel" if result is None else result.error_kind
    except Exception as error:  # noqa: BLE001
        # DELIBERADO: ninguém espera por esta tarefa; a causa vai só ao log, sem destino nem código.
        failure = type(error).__name__
    if failure:
        logger.warning("login_code_delivery_failed reason=%s", failure)


def _store_unavailable(error: Exception) -> JSONResponse:
    logger.error("identity_store_unavailable error_type=%s", type(error).__name__)
    return JSONResponse({"error": "code_login_unavailable"}, 503, _NO_STORE)


class _Body(BaseModel):
    # Um campo com o nome errado seria ignorado, e revogar uma sessão viraria revogar todas.
    model_config = ConfigDict(extra="forbid")


class CodeBody(_Body):
    email: str = Field(max_length=254)
    previous: str = Field(default="", max_length=128)


class VerifyBody(_Body):
    challenge: str = Field(max_length=128)
    code: str = Field(max_length=16)


class RevokeBody(_Body):
    session_id: str | None = Field(default=None, max_length=64)


@router.post("/api/auth/code")
async def request_code(body: CodeBody, request: Request, background: BackgroundTasks):
    if not await asyncio.to_thread(code_login_available, request.app):
        return JSONResponse({"error": "code_login_unavailable"}, 503, _NO_STORE)
    home = _home(request.app)
    policy = LoginPolicy()
    try:
        created = await asyncio.to_thread(
            IdentityStore(home).request_code,
            body.email,
            source=request.client.host if request.client else "",
            previous=body.previous,
        )
    except InvalidUser as error:
        return JSONResponse({"error": "invalid_email", "message": str(error)}, 422, _NO_STORE)
    except TooManyRequests as error:
        return JSONResponse(
            {"error": "too_many_requests", "retry_after": error.retry_after},
            429,
            {**_NO_STORE, "Retry-After": str(error.retry_after)},
        )
    except _STORE_ERRORS as error:
        return _store_unavailable(error)
    if created.code and created.email:
        background.add_task(
            _deliver, home, created.email, created.code, round(policy.code_ttl / 60)
        )
    return JSONResponse(
        {
            "challenge": created.challenge,
            "expires_in": round(policy.code_ttl),
            "resend_after": round(policy.resend_after),
        },
        202,
        _NO_STORE,
        background=background,
    )


@router.post("/api/auth/verify")
async def verify_code(body: VerifyBody, request: Request, response: Response):
    from kairos_web.auth_events import record_auth_denied
    from kairos_web.server import set_session_cookie

    try:
        token = await asyncio.to_thread(
            IdentityStore(_home(request.app)).verify_code,
            body.challenge,
            body.code.strip(),
            device=request.headers.get("user-agent", ""),
        )
    except _STORE_ERRORS as error:
        return _store_unavailable(error)
    if token is None:
        await asyncio.gather(asyncio.sleep(0.4), record_auth_denied(request, "login_code_invalid"))
        return JSONResponse({"error": "invalid_code"}, 401, _NO_STORE)
    set_session_cookie(request, response, token, max_age=round(LoginPolicy().session_ttl))
    response.headers.update(_NO_STORE)
    return {"authenticated": True}


def _account(request: Request) -> tuple[IdentityStore, WebUser | None, str | None]:
    """A conta que a tela administra: a da sessão ou, com o token, a única do home."""
    from kairos_web.server import _credencial, _token_ok

    store = IdentityStore(_home(request.app))
    credential = _credencial(request)
    # Uma sessão encerrada no meio do pedido não pode cair na conta de outra pessoa.
    user = store.active_user() if _token_ok(credential) else store.session_user(credential)
    return store, user, credential


@router.get("/api/auth/sessions")
def list_sessions(request: Request):
    try:
        return _session_list(request)
    except _STORE_ERRORS as error:
        return _store_unavailable(error)


def _session_list(request: Request) -> JSONResponse:
    store, user, credential = _account(request)
    if user is None:
        return JSONResponse({"user": None, "sessions": [], "access": []}, headers=_NO_STORE)
    current = store.session_id(credential)
    return JSONResponse(
        {
            "user": {"email": user.email, "name": user.name, "role": user.role},
            "sessions": [
                {**session, "current": session["id"] == current}
                for session in store.sessions(user.id)
            ],
            "access": store.access_log(user.id, 20),
        },
        headers=_NO_STORE,
    )


@router.post("/api/auth/sessions/revoke")
def revoke_sessions(body: RevokeBody, request: Request):
    """Sem `session_id`, encerra todas as sessões, inclusive a atual."""
    try:
        store, user, _ = _account(request)
        count = store.revoke_sessions(user.id, body.session_id) if user else 0
    except _STORE_ERRORS as error:
        return _store_unavailable(error)
    return JSONResponse({"revoked": count}, headers=_NO_STORE)
