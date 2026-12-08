"""Catálogo e seleção para a sessão canônica do coordenador protegido."""

from __future__ import annotations

import asyncio
import logging
import sqlite3
from contextlib import closing
from pathlib import Path

from fastapi import APIRouter, Request
from starlette.requests import ClientDisconnect

from kairos_integration.protected_chat import ProtectedModelUnavailable, protected_io
from kairos_providers.adapter_contract import ProviderError
from kairos_providers.catalog import UnknownModelError
from kairos_providers.contracts import (
    CatalogModel,
    CatalogOrigin,
    ProviderModelRef,
    SelectionReason,
)
from kairos_providers.gateway import ProviderGateway
from kairos_security.credentials import VaultError
from kairos_state.connection import connect, read_connection
from kairos_state.repositories import SessionRepository
from kairos_state.repositories.sessions import PersistedSelection
from kairos_web.protected_chat import ProtectedChatWeb, _ingress, _json, _response

logger = logging.getLogger(__name__)
router = APIRouter()


def model_reference(ref: ProviderModelRef) -> dict[str, str]:
    return {"provider": ref.provider, "model": ref.model}


class ProtectedModels:
    def __init__(
        self, database: Path, session: str, default: ProviderModelRef, gateway: ProviderGateway
    ) -> None:
        self._database = database
        self._session = session
        self._default = default
        self._gateway = gateway
        self._offered: frozenset[ProviderModelRef] | None = None
        self._refresh_lock = asyncio.Lock()
        default_metadata = self._metadata(default)
        self._free_only = bool(default_metadata and default_metadata.is_free)

    def _stored(self) -> PersistedSelection | None:
        with read_connection(self._database) as db:
            return SessionRepository(db).selection(self._session)

    def _save(self, ref: ProviderModelRef) -> None:
        with closing(connect(self._database)) as db:
            sessions = SessionRepository(db)
            if sessions.get(self._session) is None:
                raise ProtectedModelUnavailable
            sessions.set_selection(self._session, ref, {}, reason=SelectionReason.PROTECTED_BINDING)

    def _metadata(self, ref: ProviderModelRef) -> CatalogModel | None:
        try:
            return self._gateway.catalog.find(ref)
        except UnknownModelError:
            return None

    def _eligible(self, model: CatalogModel) -> bool:
        return (
            model.ref.provider == self._default.provider
            and model.is_selectable()
            and model.capabilities.tools is True
            and (not self._free_only or model.is_free)
            and (self._offered is None or model.ref == self._default or model.ref in self._offered)
        )

    def _ready(self, ref: ProviderModelRef) -> bool:
        try:
            state = self._gateway.credential_state(ref.provider)
            if state == "not_required":
                return True
            return state == "configured" and self._gateway.prepare(ref).credential_id is not None
        except VaultError:
            return False

    async def _refresh(self) -> None:
        async with self._refresh_lock:
            try:
                async with asyncio.timeout(5):
                    catalog = await self._gateway.refresh(self._default.provider)
            except (TimeoutError, ProviderError, VaultError, OSError, ValueError) as exc:
                logger.warning(
                    "protected_model_catalog_unavailable", extra={"error_type": type(exc).__name__}
                )
                return
            if catalog.source == CatalogOrigin.DYNAMIC:
                self._offered = frozenset(model.ref for model in catalog.models)

    async def list(self, *, refresh: bool = True) -> dict:
        ready = await asyncio.to_thread(self._ready, self._default)
        if refresh and ready:
            await self._refresh()
        persisted = await asyncio.to_thread(self._stored)
        ref = self._default if persisted is None else persisted.ref
        metadata = self._metadata(ref)
        options = self._gateway.catalog.list_models(provider=self._default.provider)
        return {
            "selected": {
                **model_reference(ref),
                "available": ready
                and (persisted is None or (metadata is not None and self._eligible(metadata))),
            },
            "provider_ready": ready,
            "models": [
                {
                    **model_reference(model.ref),
                    "name": model.display_name,
                    "free": model.is_free,
                }
                for model in options
                if ready and self._eligible(model)
            ],
        }

    async def select(self, ref: ProviderModelRef) -> None:
        async with self._refresh_lock:
            metadata = self._metadata(ref)
            if metadata is None or not self._eligible(metadata):
                raise LookupError
            if not await asyncio.to_thread(self._ready, ref):
                raise ProtectedModelUnavailable
            await protected_io(self._save, ref)

    async def for_turn(self) -> ProviderModelRef:
        persisted = await asyncio.to_thread(self._stored)
        ref = self._default if persisted is None else persisted.ref
        if persisted is not None:
            metadata = self._metadata(ref)
            if metadata is None or not self._eligible(metadata):
                raise ProtectedModelUnavailable
        if not await asyncio.to_thread(self._ready, ref):
            raise ProtectedModelUnavailable
        return ref


@router.get("/api/protected/models")
async def models(request: Request, refresh: bool = True):
    status_code, authorization = _ingress(request, scheme="https", require_origin=False)
    if not isinstance(authorization, ProtectedChatWeb):
        return _response(status_code, {"error": authorization})
    try:
        return _response(200, await request.app.state.protected_models.list(refresh=refresh))
    except (OSError, sqlite3.Error) as exc:
        logger.warning("protected_model_read_failed", extra={"error_type": type(exc).__name__})
        return _response(503, {"error": "protected_model_unavailable"})


@router.post("/api/protected/models")
async def select_model(request: Request):
    status_code, authorization = _ingress(request, scheme="https")
    if not isinstance(authorization, ProtectedChatWeb):
        return _response(status_code, {"error": authorization})
    error = {"error": "protected_model_invalid"}
    if request.scope.get("query_string") or request.headers.getlist("content-type") != [
        "application/json"
    ]:
        return _response(400, error)
    try:
        body = bytearray()
        async for chunk in request.stream():
            if len(body) + len(chunk) > 1024:
                return _response(400, error)
            body.extend(chunk)
        data = _json(body.decode("utf-8"))
        if not isinstance(data, dict) or data.keys() != {"provider", "model"}:
            return _response(400, error)
        if not all(isinstance(value, str) and value.strip() for value in data.values()):
            return _response(400, error)
        ref = ProviderModelRef(data["provider"], data["model"])
    except (ClientDisconnect, ValueError, RecursionError):
        return _response(400, error)
    try:
        await request.app.state.protected_models.select(ref)
    except LookupError:
        return _response(422, {"error": "protected_model_ineligible"})
    except (OSError, sqlite3.Error, ProtectedModelUnavailable) as exc:
        logger.warning("protected_model_save_failed", extra={"error_type": type(exc).__name__})
        return _response(503, {"error": "protected_model_unavailable"})
    return _response(200, model_reference(ref))
