"""Situação, ativação e consumo da conta Claude. Nenhuma resposta contém tokens."""

from __future__ import annotations

import asyncio
import time
from pathlib import Path

from fastapi import APIRouter, HTTPException, Request
from fastapi.responses import JSONResponse

from kairos_providers.claude_account import CLAUDE_PROVIDER, ClaudeAccount, ClaudeAccountError
from kairos_providers.composition import build_provider_gateway
from kairos_security.credentials import VaultError

router = APIRouter(prefix="/api/providers/claude/account")
_HEADERS = {"Cache-Control": "no-store"}
_REFUSED = {409: {"description": "A conta não pôde ser usada"}}
#: O painel e o Chat perguntam a cada resposta; o número muda devagar.
_USAGE_SECONDS = 60


def _home(request: Request) -> Path:
    from kairos_web.server import _application_home

    return Path(_application_home(request.app))


async def _run(call, *args, **kwargs):
    try:
        return await asyncio.to_thread(call, *args, **kwargs)
    except ClaudeAccountError as exc:
        raise HTTPException(409, str(exc)) from None
    except (VaultError, OSError):
        raise HTTPException(503, "Cofre de credenciais indisponível.") from None


async def _enabled(home: Path) -> bool:
    gateway = build_provider_gateway(home)
    try:
        return await _run(gateway.has_active_credential, CLAUDE_PROVIDER)
    finally:
        await gateway.aclose()


async def _status(home: Path) -> JSONResponse:
    enabled = await _enabled(home)
    status = await _run(ClaudeAccount(home).status, enabled=enabled)
    return JSONResponse(status, headers=_HEADERS)


@router.get("", responses=_REFUSED)
async def claude_status(request: Request):
    return await _status(_home(request))


@router.post("/enable", responses=_REFUSED)
async def enable_claude(request: Request):
    home = _home(request)
    await _run(ClaudeAccount(home).enable)
    return await _status(home)


@router.get("/usage", responses=_REFUSED)
async def claude_usage(request: Request):
    home = _home(request)
    if not await _enabled(home):
        raise HTTPException(409, "A conta Claude não está ativada no Kairos.")
    state = request.app.state
    saved_home, saved_at, windows = getattr(state, "claude_usage", (None, 0.0, None))
    if saved_home != home or time.monotonic() - saved_at > _USAGE_SECONDS:
        windows = await _run(ClaudeAccount(home).usage)
        state.claude_usage = (home, time.monotonic(), windows)
    return JSONResponse({"windows": windows}, headers=_HEADERS)
