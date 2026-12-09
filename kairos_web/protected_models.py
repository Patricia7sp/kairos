"""Catálogo e seleção para a sessão canônica do coordenador protegido."""

from __future__ import annotations

import asyncio
import logging
import sqlite3
from contextlib import closing
from dataclasses import replace
from pathlib import Path
from time import monotonic, time

from fastapi import APIRouter, Request
from starlette.requests import ClientDisconnect

from kairos_integration.protected_chat import ProtectedModelUnavailable, protected_io
from kairos_providers.adapter_contract import ProviderError
from kairos_providers.contracts import (
    CatalogModel,
    CatalogOrigin,
    ProviderModelRef,
    SelectionReason,
)
from kairos_providers.gateway import ProviderCatalogResult, ProviderGateway
from kairos_security.credentials import VaultError
from kairos_state.connection import connect, read_connection
from kairos_state.repositories import SessionRepository
from kairos_state.repositories.sessions import PersistedSelection
from kairos_web.protected_chat import ProtectedChatWeb, _ingress, _json, _response

logger = logging.getLogger(__name__)
router = APIRouter()
_REFRESH_INTERVAL = 60.0
_REFRESH_RETRY_INTERVAL = 10.0


def model_reference(ref: ProviderModelRef) -> dict[str, str]:
    return {"provider": ref.provider, "model": ref.model}


def _has_nonzero_price(model: CatalogModel) -> bool:
    return any(
        amount is not None and amount > 0
        for amount in (model.price.prompt, model.price.completion, model.price.request)
    )


def _provider_confirms_free(model: CatalogModel) -> bool:
    if model.ref.provider == "openrouter":
        return model.is_free
    return model.price.prompt == model.price.completion == model.price.request == 0


def _paid_choices_allowed(default: CatalogModel | None) -> bool | None:
    if default is None:
        return None
    if _provider_confirms_free(default):
        return False
    return True if _has_nonzero_price(default) else None


class ProtectedModels:
    def __init__(
        self, database: Path, session: str, default: ProviderModelRef, gateway: ProviderGateway
    ) -> None:
        self._database = database
        self._session = session
        self._default = default
        self._gateway = gateway
        self._catalog_result: ProviderCatalogResult | None = None
        self._next_refresh = 0.0
        self._refresh_lock = asyncio.Lock()
        self._allows_paid: bool | None = None
        self._record_catalog(gateway.cached_catalog(default.provider))

    def _stored(self) -> PersistedSelection | None:
        with read_connection(self._database) as db:
            return SessionRepository(db).selection(self._session)

    def _save(self, ref: ProviderModelRef) -> None:
        with closing(connect(self._database)) as db:
            sessions = SessionRepository(db)
            if sessions.get(self._session) is None:
                raise ProtectedModelUnavailable
            sessions.set_selection(self._session, ref, {}, reason=SelectionReason.PROTECTED_BINDING)

    def _valid_catalog(self) -> ProviderCatalogResult | None:
        catalog = self._catalog_result
        if catalog is not None and catalog.expires_at is not None and time() <= catalog.expires_at:
            return catalog
        return None

    @staticmethod
    def _free(model: CatalogModel) -> bool:
        return _provider_confirms_free(model) and not _has_nonzero_price(model)

    def _record_catalog(self, result: ProviderCatalogResult) -> None:
        self._catalog_result = result
        if self._allows_paid is False or self._valid_catalog() is None:
            return
        default = next((model for model in result.models if model.ref == self._default), None)
        policy = _paid_choices_allowed(default)
        if policy is not None:
            self._allows_paid = policy

    def _preserve_valid_cache(self) -> None:
        current = self._valid_catalog()
        self._catalog_result = (
            replace(current, source=CatalogOrigin.CACHE) if current is not None else None
        )

    def _eligible_models(
        self, catalog: ProviderCatalogResult
    ) -> dict[ProviderModelRef, CatalogModel]:
        return {
            model.ref: model
            for model in catalog.models
            if (
                model.ref.provider == self._default.provider
                and model.is_selectable()
                and model.capabilities.tools is True
                and (self._allows_paid is True or self._free(model))
            )
        }

    async def _refresh(self) -> None:
        async with self._refresh_lock:
            if monotonic() < self._next_refresh:
                return
            self._next_refresh = monotonic() + _REFRESH_RETRY_INTERVAL
            try:
                async with asyncio.timeout(5):
                    catalog = await self._gateway.refresh(self._default.provider)
            except (TimeoutError, ProviderError, VaultError, OSError, ValueError) as exc:
                logger.warning(
                    "protected_model_catalog_unavailable", extra={"error_type": type(exc).__name__}
                )
                self._preserve_valid_cache()
                return
            if catalog.source is CatalogOrigin.CACHE and (
                catalog.expires_at is None or time() > catalog.expires_at
            ):
                self._preserve_valid_cache()
                return
            self._record_catalog(catalog)
            if catalog.source is CatalogOrigin.DYNAMIC:
                self._next_refresh = monotonic() + _REFRESH_INTERVAL

    async def list(self, *, refresh: bool = True) -> dict:
        persisted = await asyncio.to_thread(self._stored)
        ready = await asyncio.to_thread(self._gateway.has_active_credential, self._default.provider)
        if ready and (refresh or (persisted is not None and self._valid_catalog() is None)):
            await self._refresh()
        ref = self._default if persisted is None else persisted.ref
        catalog = self._valid_catalog()
        options = self._eligible_models(catalog) if ready and catalog is not None else {}
        return {
            "selected": {
                **model_reference(ref),
                "available": ready and (persisted is None or ref in options),
            },
            "provider_ready": ready,
            "catalog_state": catalog.source.value if catalog is not None else "unavailable",
            "models": [
                {
                    **model_reference(model.ref),
                    "name": model.display_name,
                    "free": self._free(model),
                }
                for model in sorted(
                    options.values(),
                    key=lambda item: (item.display_name.casefold(), item.ref.model),
                )
            ],
        }

    async def select(self, ref: ProviderModelRef) -> None:
        if ref.provider != self._default.provider:
            raise LookupError
        if not await asyncio.to_thread(self._gateway.has_active_credential, ref.provider):
            raise ProtectedModelUnavailable
        await self._refresh()
        async with self._refresh_lock:
            catalog = self._valid_catalog()
            if catalog is None:
                raise ProtectedModelUnavailable
            if ref not in self._eligible_models(catalog):
                raise LookupError
            await protected_io(self._save, ref)

    async def for_turn(self) -> ProviderModelRef:
        persisted = await asyncio.to_thread(self._stored)
        ref = self._default if persisted is None else persisted.ref
        if ref.provider != self._default.provider or not await asyncio.to_thread(
            self._gateway.has_active_credential, ref.provider
        ):
            raise ProtectedModelUnavailable
        if persisted is not None:
            await self._refresh()
            catalog = self._valid_catalog()
            if catalog is None or ref not in self._eligible_models(catalog):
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
