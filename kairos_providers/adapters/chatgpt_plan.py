"""Responses API com o plano ChatGPT da pessoa, em vez de uma chave de API."""

from __future__ import annotations

import asyncio
import json
from typing import Any

import httpx

from kairos_providers.adapter_contract import AdapterRequest, ProviderError, ProviderErrorKind
from kairos_providers.adapters.openai_responses import (
    OpenAIResponsesAdapter,
    _bearer,
    _input_for,
    _tool_for,
)
from kairos_providers.base import ConnectionStatus
from kairos_providers.chatgpt_account import (
    CHATGPT_AUTH_METHOD,
    CHATGPT_PROVIDER,
    ChatGPTAccount,
)
from kairos_providers.contracts import (
    CatalogModel,
    CatalogOrigin,
    ModelCapabilities,
    ProviderDescriptor,
    ProviderModelRef,
)

__all__ = ["ChatGPTPlanAdapter"]


class ChatGPTPlanAdapter(OpenAIResponsesAdapter):
    """Mesmo protocolo, com token renovável e o subconjunto aceito pelo plano."""

    __slots__ = ("_account", "_client_id")

    descriptor = ProviderDescriptor(CHATGPT_PROVIDER, "ChatGPT", (CHATGPT_AUTH_METHOD,))

    def __init__(self, http: httpx.AsyncClient, account: ChatGPTAccount, client_id: str) -> None:
        super().__init__(http, "")
        self._account = account
        self._client_id = client_id

    def __repr__(self) -> str:
        return f"{type(self).__name__}(http=<configured>, account=<redacted>)"

    async def _headers(self) -> dict[str, str]:
        return _bearer(await asyncio.to_thread(self._account.access_token, self._client_id))

    @staticmethod
    def _raise_for_status(response: httpx.Response) -> None:
        try:
            OpenAIResponsesAdapter._raise_for_status(response)
        except ProviderError as exc:
            # Sem código próprio, 403 é política ou região: entrar de novo não resolve.
            if response.status_code == 403 and exc.kind is ProviderErrorKind.AUTH:
                raise ProviderError(ProviderErrorKind.PLAN_UNAVAILABLE, retryable=False) from None
            raise

    async def discover_models(self) -> tuple[CatalogModel, ...]:
        """O catálogo desta conta tem formato próprio e já diz o que deve ser exibido."""
        response = await self._request("GET", "/models")
        try:
            document = response.json()
        except json.JSONDecodeError as exc:
            raise ProviderError(ProviderErrorKind.INTERNAL, retryable=False) from exc
        records = document.get("models") if isinstance(document, dict) else None
        if not isinstance(records, list):
            raise ProviderError(ProviderErrorKind.INTERNAL, retryable=False)
        models: dict[str, CatalogModel] = {}
        for record in records:
            if not isinstance(record, dict) or record.get("visibility") != "list":
                continue
            slug, name = record.get("slug"), record.get("display_name")
            if not isinstance(slug, str) or not slug.strip():
                continue
            models[slug] = CatalogModel(
                ref=ProviderModelRef(CHATGPT_PROVIDER, slug),
                display_name=name if isinstance(name, str) and name.strip() else slug,
                capabilities=ModelCapabilities(chat=True, streaming=True, tools=True),
                origins=frozenset({CatalogOrigin.DYNAMIC}),
            )
        return tuple(models.values())

    async def test_connection(self) -> ConnectionStatus:
        try:
            models = await self.discover_models()
        except ProviderError as exc:
            return ConnectionStatus(False, CHATGPT_PROVIDER, exc.message, 0)
        return ConnectionStatus(
            True, CHATGPT_PROVIDER, "Conta ChatGPT conectada e com acesso aos modelos", len(models)
        )

    def _payload_for(self, request: AdapterRequest) -> dict[str, Any]:
        """O plano recusa temperatura, teto de saída e outros controles: não são enviados."""
        if request.model.provider != CHATGPT_PROVIDER:
            raise ProviderError(ProviderErrorKind.INCOMPATIBLE, retryable=False)
        items = _input_for(request)
        for item in items:
            if item.get("role") == "system":
                item["role"] = "developer"
        if request.tools:
            # Esta rota não aceita funções soltas em `tools`.
            items.insert(
                0,
                {
                    "type": "additional_tools",
                    "role": "developer",
                    "tools": [_tool_for(tool) for tool in request.tools],
                },
            )
        payload: dict[str, Any] = {
            "model": request.model.model,
            "input": items,
            "stream": True,
            "store": False,
        }
        effort = request.parameters.get("reasoning_effort")
        if isinstance(effort, str) and effort:
            payload["reasoning"] = {"effort": effort}
        return payload
