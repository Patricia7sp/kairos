"""Gastos com modelos cobrados por uso: totais, tetos e provedores liberados."""

from __future__ import annotations

import asyncio
import logging
import sqlite3
from pathlib import Path
from typing import Any

from fastapi import APIRouter, HTTPException, Request
from fastapi.responses import JSONResponse

from kairos_integration.spending import needs_release
from kairos_providers.composition import build_provider_gateway
from kairos_state.spending import (
    PeriodSpending,
    SpendingPolicy,
    SpendingPolicyError,
    SpendingStore,
)

router = APIRouter(prefix="/api/spending")
logger = logging.getLogger(__name__)
_HEADERS = {"Cache-Control": "no-store"}
_FIELDS = {"daily_usd", "monthly_usd", "unpriced_providers", "time_zone"}


def _home(request: Request) -> Path:
    from kairos_web.server import _application_home

    return Path(_application_home(request.app))


def _period(period: PeriodSpending) -> dict[str, Any]:
    return {
        "spent_usd": period.spent_usd,
        "limit_usd": period.limit_usd,
        "unknown_calls": period.unknown_calls,
        "state": period.state,
    }


async def _unpriced(home: Path, allowed: frozenset[str]) -> list[dict[str, Any]]:
    """Provedores que a pessoa pode liberar: os configurados e os já liberados."""
    gateway = build_provider_gateway(home)
    try:
        return [
            {"id": item.id, "name": item.display_name, "allowed": item.id in allowed}
            for item in gateway.registry.list_descriptors()
            if needs_release(item.id, gateway.billing_mode(item.id))
            and (item.id in allowed or gateway.credential_state(item.id) != "not_configured")
        ]
    finally:
        await gateway.aclose()


async def _payload(home: Path) -> JSONResponse:
    try:
        report = await asyncio.to_thread(SpendingStore(home).report)
    except (OSError, sqlite3.Error, SpendingPolicyError):
        logger.exception("registro de gastos ilegível")
        raise HTTPException(503, "O registro de gastos está indisponível.") from None
    return JSONResponse(
        {
            "today": _period(report.today),
            "month": _period(report.month),
            "providers": [
                {"provider": name, "spent_usd": spent} for name, spent in report.providers
            ],
            "unpriced": await _unpriced(home, report.policy.unpriced_providers),
            "time_zone": report.policy.time_zone,
        },
        headers=_HEADERS,
    )


@router.get("")
async def get_spending(request: Request):
    return await _payload(_home(request))


@router.put("")
async def put_spending(request: Request):
    home = _home(request)
    try:
        body = await request.json()
        if not isinstance(body, dict) or set(body) != _FIELDS:
            raise SpendingPolicyError("Pedido inválido.")
        providers = body["unpriced_providers"]
        if not isinstance(providers, list) or not all(isinstance(p, str) for p in providers):
            raise SpendingPolicyError("Lista de provedores inválida.")
        policy = SpendingPolicy(**{**body, "unpriced_providers": frozenset(providers)})
        await asyncio.to_thread(SpendingStore(home).save_policy, policy)
    except SpendingPolicyError as error:
        raise HTTPException(422, str(error)) from None
    except ValueError:
        raise HTTPException(422, "Pedido inválido.") from None
    except (OSError, sqlite3.Error):
        raise HTTPException(500, "Não foi possível salvar. Tente novamente.") from None
    return await _payload(home)
