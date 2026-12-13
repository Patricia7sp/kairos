"""Catálogo híbrido de modelos com precedência explícita de fontes."""

from __future__ import annotations

import time
from collections.abc import Callable, Iterable
from dataclasses import dataclass, replace

from kairos_providers.contracts import (
    CatalogModel,
    CatalogOrigin,
    ModelCapabilities,
    ProviderModelRef,
)

_ORIGIN_PRIORITY = {
    CatalogOrigin.CACHE: 0,
    CatalogOrigin.CURATED: 1,
    CatalogOrigin.DYNAMIC: 2,
}


# A curadoria pode definir o nome, mas a tarifa observada no provedor é mais atual.
_PRICE_PRIORITY = {
    CatalogOrigin.CURATED: 0,
    CatalogOrigin.CACHE: 1,
    CatalogOrigin.DYNAMIC: 2,
}


def _complete_capabilities(
    primary: ModelCapabilities, fallback: ModelCapabilities
) -> ModelCapabilities:
    return ModelCapabilities(
        chat=primary.chat if primary.chat is not None else fallback.chat,
        tools=primary.tools if primary.tools is not None else fallback.tools,
        vision=primary.vision if primary.vision is not None else fallback.vision,
        streaming=(primary.streaming if primary.streaming is not None else fallback.streaming),
        context_length=(
            primary.context_length
            if primary.context_length is not None
            else fallback.context_length
        ),
        max_output_tokens=(
            primary.max_output_tokens
            if primary.max_output_tokens is not None
            else fallback.max_output_tokens
        ),
    )


def _complete_model_metadata(primary: CatalogModel, fallback: CatalogModel) -> CatalogModel:
    """Mantém metadados válidos quando uma fonte de maior prioridade os omite."""
    return replace(
        primary,
        supported_parameters=primary.supported_parameters or fallback.supported_parameters,
        input_modalities=primary.input_modalities or fallback.input_modalities,
        output_modalities=primary.output_modalities or fallback.output_modalities,
        expiration_date=primary.expiration_date or fallback.expiration_date,
    )


@dataclass(frozen=True)
class CatalogSnapshot:
    models: tuple[CatalogModel, ...]
    fetched_at: float
    expires_at: float

    def is_valid(self, now: float) -> bool:
        return now <= self.expires_at

    def reconcile_prices(self, previous: CatalogSnapshot | None) -> CatalogSnapshot:
        """Nenhuma tarifa reaproveitada pode sobreviver à validade de sua fonte."""
        if previous is None or not previous.is_valid(self.fetched_at):
            return self
        prices = {model.ref: model.price for model in previous.models}
        merged = []
        expires_at = self.expires_at
        for model in self.models:
            old = prices.get(model.ref)
            price = model.price.with_known_charges(old) if old is not None else model.price
            if price == model.price:
                merged.append(model)
            else:
                merged.append(replace(model, price=price))
                expires_at = min(expires_at, previous.expires_at)
        return CatalogSnapshot(
            models=tuple(merged), fetched_at=self.fetched_at, expires_at=expires_at
        )


class UnknownModelError(LookupError):
    """Indica que a referência não existe no catálogo disponível."""


class ModelCatalog:
    def __init__(self, *, clock: Callable[[], float] = time.time) -> None:
        self._clock = clock
        self._models: dict[ProviderModelRef, CatalogModel] = {}
        self._priorities: dict[ProviderModelRef, int] = {}
        self._price_priorities: dict[ProviderModelRef, int] = {}
        self._snapshots: dict[str, CatalogSnapshot] = {}

    def merge(self, models: Iterable[CatalogModel], *, origin: CatalogOrigin) -> None:
        priority = _ORIGIN_PRIORITY[origin]
        price_priority = _PRICE_PRIORITY[origin]
        for incoming in models:
            ref = incoming.ref
            current = self._models.get(ref)
            if current is None:
                self._models[ref] = replace(incoming, origins=incoming.origins | {origin})
                self._priorities[ref] = priority
                self._price_priorities[ref] = price_priority
                continue
            primary, fallback = current, incoming
            if priority >= self._priorities[ref]:
                primary, fallback = incoming, current
                self._priorities[ref] = priority
            price = current.price
            if price_priority >= self._price_priorities[ref]:
                price = incoming.price
                self._price_priorities[ref] = price_priority
            self._models[ref] = replace(
                _complete_model_metadata(primary, fallback),
                price=price,
                capabilities=_complete_capabilities(primary.capabilities, fallback.capabilities),
                origins=current.origins | incoming.origins | {origin},
            )

    def load_snapshot(self, snapshot: CatalogSnapshot) -> None:
        now = self._clock()
        if not snapshot.is_valid(now):
            return
        providers = {model.ref.provider for model in snapshot.models}
        if any(
            (current := self._snapshots.get(provider)) is not None
            and current.is_valid(now)
            and snapshot.fetched_at < current.fetched_at
            for provider in providers
        ):
            return
        for provider in providers:
            self._snapshots[provider] = snapshot
        self.merge(snapshot.models, origin=CatalogOrigin.CACHE)

    def find(self, ref: ProviderModelRef) -> CatalogModel:
        try:
            return self._models[ref]
        except KeyError as exc:
            raise UnknownModelError(f"{ref.provider}/{ref.model}") from exc

    def list_models(
        self, provider: str | None = None, *, include_preview: bool = False
    ) -> list[CatalogModel]:
        models = (
            model
            for model in self._models.values()
            if (provider is None or model.ref.provider == provider)
            and model.is_selectable(include_preview=include_preview)
        )
        return sorted(
            models,
            key=lambda model: (
                model.display_name.casefold(),
                model.ref.provider,
                model.ref.model,
            ),
        )
