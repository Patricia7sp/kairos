"""Sobre mim: o texto pessoal e as versões exatas do que o modelo recebe."""

from __future__ import annotations

import asyncio
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from fastapi import APIRouter, HTTPException, Request
from fastapi.responses import JSONResponse

from kairos_integration.identity import (
    MAX_ABOUT_ME_CHARS,
    AboutMe,
    AboutMeError,
    build_identity_text,
    load_about_me,
    save_about_me,
)

router = APIRouter(prefix="/api/about-me")
_HEADERS = {"Cache-Control": "no-store"}


def _home(request: Request) -> Path:
    from kairos_web.server import _application_home

    return Path(_application_home(request.app))


def _payload(request: Request, about: AboutMe, *, readable: bool = True) -> dict[str, Any]:
    """As duas versões que existem: a de cada turno depende do modelo da conversa."""
    now = datetime.now(UTC)
    zone = request.query_params.get("time_zone")

    def preview(sends: bool) -> str:
        return build_identity_text(now=now, personal=about.text if sends else "", time_zone=zone)

    return {
        "text": about.text,
        "enabled": about.enabled,
        "free_models": about.free_models,
        "max_chars": MAX_ABOUT_ME_CHARS,
        "readable": readable,
        "preview_paid": preview(about.enabled),
        "preview_free": preview(about.enabled and about.free_models),
    }


@router.get("")
async def get_about_me(request: Request):
    try:
        about, readable = await asyncio.to_thread(load_about_me, _home(request)), True
    except AboutMeError:
        about, readable = AboutMe(), False
    return JSONResponse(_payload(request, about, readable=readable), headers=_HEADERS)


@router.put("")
async def put_about_me(request: Request):
    try:
        body = await request.json()
        if not isinstance(body, dict) or set(body) != {"text", "enabled", "free_models"}:
            raise AboutMeError("Pedido inválido.")
        about = AboutMe(**body)
        await asyncio.to_thread(save_about_me, _home(request), about)
    except AboutMeError as error:
        raise HTTPException(422, str(error)) from None
    except ValueError:
        raise HTTPException(422, "Pedido inválido.") from None
    except OSError:
        raise HTTPException(500, "Não foi possível salvar. Tente novamente.") from None
    return JSONResponse(_payload(request, about), headers=_HEADERS)
