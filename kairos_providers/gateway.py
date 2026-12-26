"""Composição do catálogo, registry e cofre para adapters de providers."""

from __future__ import annotations

import time
from collections.abc import Callable, Mapping
from contextlib import nullcontext
from dataclasses import dataclass
from types import MappingProxyType
from typing import Any

from kairos_providers.adapter_contract import ProviderAdapter, ProviderError
from kairos_providers.base import ConnectionStatus
from kairos_providers.catalog import CatalogSnapshot, ModelCatalog, UnknownModelError
from kairos_providers.catalog_store import CatalogSnapshotStore
from kairos_providers.contracts import (
    CatalogModel,
    CatalogOrigin,
    ModelPrice,
    ProviderModelRef,
)
from kairos_providers.provider_registry import ProviderAdapterRegistry
from kairos_security.credentials import (
    CredentialMetadata,
    CredentialNotFoundError,
    CredentialRef,
    CredentialService,
    VaultError,
)


class CredentialSelectionRequiredError(VaultError):
    """Várias contas legadas não constituem uma seleção de conta."""

    def __init__(self) -> None:
        super().__init__(
            "Há várias credenciais sem seleção ativa; selecione uma credencial "
            "ou faça novo login para definir primary."
        )


@dataclass(frozen=True)
class ProviderCatalogResult:
    models: tuple[CatalogModel, ...]
    source: CatalogOrigin
    expires_at: float | None = None


@dataclass(frozen=True)
class ProviderBillingMetadata:
    """Non-secret billing identity for one provider route."""

    provider: str
    base_url: str
    mode: str


class PreparedProviderAdapter:
    """Opaque, redacted adapter factory frozen for one interaction turn."""

    __slots__ = (
        "_adapter_kwargs",
        "_registry",
        "billing",
        "cost_source",
        "credential_id",
        "price",
        "pricing_version",
        "ref",
    )

    def __init__(
        self,
        *,
        registry: ProviderAdapterRegistry,
        ref: ProviderModelRef,
        adapter_kwargs: Mapping[str, Any],
        credential_id: str | None,
        billing: ProviderBillingMetadata,
        price: ModelPrice,
        cost_source: str | None,
        pricing_version: str | None = None,
    ) -> None:
        self._registry = registry
        self._adapter_kwargs = MappingProxyType(dict(adapter_kwargs))
        self.ref = ref
        self.credential_id = credential_id
        self.billing = billing
        self.price = price
        self.cost_source = cost_source
        self.pricing_version = pricing_version

    def create_adapter(self) -> ProviderAdapter:
        return self._registry.create(self.ref.provider, **dict(self._adapter_kwargs))

    def __repr__(self) -> str:
        return (
            f"{type(self).__name__}(ref={self.ref!r}, credential_id={self.credential_id!r}, "
            f"billing={self.billing!r}, adapter_config=<redacted>)"
        )


class ProviderGateway:
    """Único consumidor de factories, resolvendo segredos apenas ao criar adapters."""

    def __init__(
        self,
        registry: ProviderAdapterRegistry,
        catalog: ModelCatalog,
        credentials: CredentialService,
        snapshot_store: CatalogSnapshotStore,
        *,
        clock: Callable[[], float] = time.time,
        snapshot_ttl: float = 3600.0,
        billing_routes: Mapping[str, ProviderBillingMetadata] | None = None,
    ) -> None:
        self.registry = registry
        self.catalog = catalog
        self._credentials = credentials
        self._snapshots = snapshot_store
        self._clock = clock
        self._ttl = snapshot_ttl
        self._billing_routes = dict(billing_routes or {})

    async def refresh(self, provider: str) -> ProviderCatalogResult:
        # A listagem pública não comprova acesso a inferência nem exige abrir o cofre.
        adapter = self._adapter_for_discovery(
            provider, credential_values={} if provider == "openrouter" else None
        )
        try:
            models = tuple(await adapter.discover_models())
        except ProviderError:
            return self.cached_catalog(provider)

        if any(model.ref.provider != provider for model in models):
            raise ValueError("descoberta retornou modelo de outro provider")

        now = self._clock()
        snapshot = CatalogSnapshot(models, now, now + self._ttl)
        if provider == "openrouter":
            snapshot = snapshot.reconcile_prices(self._snapshots.load(provider))
        self._snapshots.save(provider, snapshot)
        self.catalog.merge(snapshot.models, origin=CatalogOrigin.DYNAMIC)
        return ProviderCatalogResult(snapshot.models, CatalogOrigin.DYNAMIC, snapshot.expires_at)

    def create_adapter(self, ref: ProviderModelRef) -> ProviderAdapter:
        return self._create_adapter(ref.provider, model=ref.model)

    def prepare(self, ref: ProviderModelRef) -> PreparedProviderAdapter:
        """Freeze credential, billing route, and price before the first attempt."""
        descriptor = self.registry.describe(ref.provider)
        credential_id: str | None = None
        auth_method = descriptor.auth_methods[0] if descriptor.auth_methods else "local"
        metadata, kwargs = self._resolve_credential(ref.provider)
        if metadata is not None:
            credential_id = metadata.ref.credential_id
            candidate_method = getattr(metadata, "auth_method", None)
            if isinstance(candidate_method, str) and candidate_method:
                auth_method = candidate_method
        kwargs["model"] = ref.model

        try:
            catalog_model = self.catalog.find(ref)
        except UnknownModelError:
            price = ModelPrice()
            cost_source = None
        else:
            price = catalog_model.price
            cost_source = (
                "catalog"
                if any(
                    value is not None for value in (price.prompt, price.completion, price.request)
                )
                else None
            )

        billing = self._billing_routes.get(
            ref.provider,
            ProviderBillingMetadata(ref.provider, "", auth_method),
        )
        if billing.mode == "credential":
            billing = ProviderBillingMetadata(billing.provider, billing.base_url, auth_method)
        return PreparedProviderAdapter(
            registry=self.registry,
            ref=ref,
            adapter_kwargs=kwargs,
            credential_id=credential_id,
            billing=billing,
            price=price,
            cost_source=cost_source,
        )

    async def test_connection(self, provider: str) -> ConnectionStatus:
        """Testa somente o provider pedido, sem escolher um substituto."""
        return await self._test_connection(provider)

    def billing_mode(self, provider: str) -> str:
        """Como o provedor cobra: ``credential``, ``subscription`` ou ``local``."""
        route = self._billing_routes.get(provider)
        return route.mode if route is not None else "credential"

    def credential_state(self, provider: str) -> str:
        """Resume disponibilidade sem expor identidade ou abrir conexão."""
        descriptor = self.registry.describe(provider)
        if not descriptor.auth_methods:
            return "not_required"
        try:
            return "configured" if self._credentials.list(provider) else "not_configured"
        except VaultError:
            return "locked"

    def has_active_credential(self, provider: str) -> bool:
        """Verifica a disponibilidade da credencial, sem revelar seu conteúdo."""
        if not self.registry.describe(provider).auth_methods:
            return True
        transaction = getattr(self._credentials, "selection_transaction", nullcontext)
        try:
            with transaction():
                metadata = self._active_credential(provider)
                if metadata is None:
                    return False
                self._credentials.get(metadata.ref)
        except VaultError:
            return False
        return True

    def credential_management_state(self, provider: str) -> dict[str, str | bool]:
        """Nonsecret origin and whether the primary credential is locally removable."""
        try:
            entries = self._credentials.list(provider)
        except VaultError:
            return {"credential_source": "unavailable", "can_remove_credential": False}
        primary = next((entry for entry in entries if entry.ref.credential_id == "primary"), None)
        external = bool(entries) and all(entry.origin == "external" for entry in entries)
        return {
            "credential_source": "external" if external else "vault" if entries else "none",
            "can_remove_credential": primary is not None and primary.origin != "external",
        }

    async def _test_connection(
        self, provider: str, *, credential_values: Mapping[str, Any] | None = None
    ) -> ConnectionStatus:
        descriptor = self.registry.describe(provider)
        if credential_values is None:
            try:
                credential_values = self._credential_values(provider)
            except CredentialSelectionRequiredError as exc:
                return ConnectionStatus(
                    False,
                    provider,
                    str(exc),
                    auth_method=descriptor.auth_methods[0],
                    state="unavailable",
                )
            except VaultError:
                credential_values = {}
        has_credentials = bool(credential_values)
        if descriptor.auth_methods and not has_credentials:
            return ConnectionStatus(
                False,
                provider,
                "credencial inválida ou ausente",
                0,
                auth_method=descriptor.auth_methods[0],
                state="unavailable",
            )
        return await self._adapter_for_discovery(
            provider, credential_values=credential_values
        ).test_connection()

    async def test_all_connections(
        self,
        *,
        credential_resolver: Callable[[str], Mapping[str, Any]] | None = None,
    ) -> dict[str, ConnectionStatus]:
        """Expõe o estado de cada provider registrado para a ponte legada."""
        return {
            descriptor.id: await self._test_connection(
                descriptor.id,
                credential_values=(
                    dict(credential_resolver(descriptor.id))
                    if credential_resolver is not None
                    else None
                ),
            )
            for descriptor in self.registry.list_descriptors()
        }

    async def aclose(self) -> None:
        """Fecha recursos próprios; subclasses compostas fecham seus clientes."""

    async def __aenter__(self) -> ProviderGateway:
        return self

    async def __aexit__(self, exc_type: object, exc: object, traceback: object) -> None:
        await self.aclose()

    def _adapter_for_discovery(
        self, provider: str, *, credential_values: Mapping[str, Any] | None = None
    ) -> ProviderAdapter:
        return self._create_adapter(provider, credential_values=credential_values)

    def _create_adapter(
        self,
        provider: str,
        *,
        model: str | None = None,
        credential_values: Mapping[str, Any] | None = None,
    ) -> ProviderAdapter:
        if credential_values is not None:
            kwargs = dict(credential_values)
        elif self.registry.describe(provider).auth_methods:
            kwargs = self._credential_values(provider)
        else:
            kwargs = {}
        if model is not None:
            kwargs["model"] = model
        return self.registry.create(provider, **kwargs)

    def _credential_values(self, provider: str) -> dict[str, Any]:
        return self._resolve_credential(provider)[1]

    def _resolve_credential(
        self, provider: str
    ) -> tuple[CredentialMetadata | None, dict[str, Any]]:
        if not self.registry.describe(provider).auth_methods:
            return None, {}
        transaction = getattr(self._credentials, "selection_transaction", nullcontext)
        with transaction():
            metadata = self._active_credential(provider)
            values = self._credentials.get(metadata.ref).reveal() if metadata is not None else {}
            return metadata, values

    def _active_credential(self, provider: str) -> CredentialMetadata | None:
        """Primary é a seleção persistida pelo login; uma única legada é compatível."""
        if not self.registry.describe(provider).auth_methods:
            return None
        credentials = self._credentials.list(provider)
        for metadata in credentials:
            if not isinstance(metadata.ref, CredentialRef) or metadata.ref.provider != provider:
                raise VaultError("referência de credencial inválida para o provedor")
        active_ref = getattr(self._credentials, "active_ref", None)
        selected = active_ref(provider) if active_ref is not None else None
        if selected is not None:
            if not isinstance(selected, CredentialRef) or selected.provider != provider:
                raise VaultError("seleção de credencial inválida para o provedor")
            metadata = next((item for item in credentials if item.ref == selected), None)
            if metadata is None:
                raise CredentialNotFoundError(
                    "Credencial ativa indisponível; faça novo login para selecionar uma conta."
                )
            return metadata
        primary = [item for item in credentials if item.ref.credential_id == "primary"]
        if len(primary) == 1:
            return primary[0]
        if primary or len(credentials) > 1:
            raise CredentialSelectionRequiredError()
        if not credentials:
            return None
        return next(iter(credentials))

    def cached_catalog(self, provider: str) -> ProviderCatalogResult:
        """Carrega o snapshot local desde que ainda esteja dentro da validade."""
        snapshot = self._snapshots.load(provider)
        if snapshot is None or not snapshot.is_valid(self._clock()):
            return ProviderCatalogResult((), CatalogOrigin.CACHE)
        self.catalog.load_snapshot(snapshot)
        return ProviderCatalogResult(snapshot.models, CatalogOrigin.CACHE, snapshot.expires_at)
