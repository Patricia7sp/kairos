"""Aplicação do Playwright. Apenas o transporte HTTP do provedor é sintético."""

import json

import httpx

from kairos_providers.composition import _ProviderHttpClients
from kairos_web.server import app

__all__ = ["app"]


def _upstream(request: httpx.Request) -> httpx.Response:
    if request.url.host != "openrouter.ai":
        raise AssertionError("QA sem acesso a provedores externos")
    if request.url.path == "/api/v1/models":
        if "authorization" in request.headers:
            raise AssertionError("A descoberta pública não deve enviar credenciais")
        text = {"input_modalities": ["text"], "output_modalities": ["text"]}
        return httpx.Response(
            200,
            json={
                "data": [
                    {
                        "id": "qa/segundo:free",
                        "name": "Segundo modelo QA",
                        "architecture": text,
                    },
                    {
                        "id": "qa/conflito:free",
                        "name": "Modelo com tarifa",
                        "architecture": text,
                        "pricing": {"request": "0.01"},
                    },
                    {
                        "id": "qa/indefinido",
                        "name": "Modelo sem tarifa informada",
                        "architecture": text,
                    },
                ]
            },
        )
    if request.headers.get("authorization") != "Bearer fixture-kairos-local":
        return httpx.Response(401, json={"error": "invalid"})
    if request.url.path == "/api/v1/key":
        return httpx.Response(200, json={"data": {}})
    if request.url.path != "/api/v1/chat/completions":
        raise AssertionError("rota de geração inesperada")
    payload = json.loads(request.content)
    count = sum(item["role"] == "user" for item in payload["messages"])
    message = f"Resposta {count} de {payload['model']}"
    reply = {"choices": [{"delta": {"content": message}, "finish_reason": "stop"}]}
    usage = {"usage": {"prompt_tokens": 9, "completion_tokens": 4}}
    return httpx.Response(
        200,
        headers={"Content-Type": "text/event-stream"},
        content=f"data: {json.dumps(reply)}\n\ndata: {json.dumps(usage)}\n\ndata: [DONE]\n\n".encode(),
    )


def _offline_client():
    return httpx.AsyncClient(transport=httpx.MockTransport(_upstream))


if not callable(getattr(_ProviderHttpClients, "_new_http_client", None)):
    raise RuntimeError("Fábrica HTTP desconhecida, impossível isolar o provedor de QA")
_ProviderHttpClients._new_http_client = staticmethod(_offline_client)
