"""Entrada, estado e saída da conta ChatGPT. Nenhuma resposta contém tokens."""

from __future__ import annotations

import asyncio
from pathlib import Path

from fastapi import APIRouter, HTTPException, Request
from fastapi.responses import JSONResponse
from pydantic import BaseModel

from kairos_providers.chatgpt_account import ChatGPTAccount, ChatGPTAccountError, LoginAttempt
from kairos_security.credentials import VaultError

router = APIRouter(prefix="/api/providers/chatgpt/account")
_HEADERS = {"Cache-Control": "no-store"}
_REFUSED = {409: {"description": "A conta não pôde ser conectada"}}
_VAULT = "Cofre de credenciais indisponível."


class LoginRequest(BaseModel):
    new_account: bool = False


class CompleteRequest(BaseModel):
    address: str


def _account(request: Request) -> ChatGPTAccount:
    from kairos_web.server import _application_home

    return ChatGPTAccount(Path(_application_home(request.app)))


async def _run(call, *args, **kwargs):
    try:
        return await asyncio.to_thread(call, *args, **kwargs)
    except ChatGPTAccountError as exc:
        raise HTTPException(409, str(exc)) from None
    except (VaultError, OSError):
        raise HTTPException(503, _VAULT) from None


@router.get("", responses=_REFUSED)
async def account_status(request: Request):
    return JSONResponse(await _run(_account(request).status), headers=_HEADERS)


@router.post("/login", responses=_REFUSED)
async def start_login(request: Request, body: LoginRequest):
    attempt = await _run(_account(request).begin, new_account=body.new_account)
    # Um login por vez: começar de novo invalida o anterior.
    request.app.state.chatgpt_login = attempt
    return JSONResponse({"authorization_url": attempt.url}, headers=_HEADERS)


@router.post("/complete", responses=_REFUSED)
async def complete_login(request: Request, body: CompleteRequest):
    attempt: LoginAttempt | None = getattr(request.app.state, "chatgpt_login", None)
    if attempt is None:
        raise HTTPException(409, "Nenhuma entrada em andamento. Comece de novo.")
    account = _account(request)
    try:
        callback = account.read_callback(attempt, body.address)
    except ChatGPTAccountError as exc:
        raise HTTPException(409, str(exc)) from None
    # O código vale uma vez: dois envios simultâneos não podem usar a mesma tentativa.
    request.app.state.chatgpt_login = None
    await _run(account.complete, attempt, callback)
    return JSONResponse(await _run(account.status), headers=_HEADERS)


@router.delete("", responses=_REFUSED)
async def disconnect_account(request: Request):
    account = _account(request)
    revoked = await _run(account.disconnect)
    return JSONResponse(
        {**await _run(account.status), "revoked": revoked is not False}, headers=_HEADERS
    )
