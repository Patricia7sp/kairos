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
                        "id": "qa/pago",
                        "name": "Modelo pago",
                        "architecture": text,
                        "pricing": {"prompt": "0.000001", "completion": "0.000002"},
                    },
                    {
                        "id": "qa/ferramentas:free",
                        "name": "Modelo com ferramentas",
                        "architecture": text,
                        "supported_parameters": ["tools"],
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
    if payload["model"] == "qa/ferramentas:free":
        return _stream(_with_tools(payload))
    count = sum(item["role"] == "user" for item in payload["messages"])
    message = f"Resposta {count} de {payload['model']}"
    cost = 0.02 if payload["model"] == "qa/pago" else None
    return _stream({"delta": {"content": message}, "finish_reason": "stop"}, cost)


def _with_tools(payload: dict) -> dict:
    """Relata o contexto recebido e lê a skill quando ela é oferecida."""
    last = payload["messages"][-1]
    if last["role"] == "tool":
        page = json.loads(last["content"])
        return {
            "delta": {"content": f"Skill lida: {page['text'].splitlines()[-1]}"},
            "finish_reason": "stop",
        }
    offered = {tool["function"]["name"] for tool in payload.get("tools", [])}
    if "skill_view" in offered:
        call = {
            "index": 0,
            "id": "ler-skill",
            "type": "function",
            "function": {"name": "skill_view", "arguments": '{"name": "revisar-docs"}'},
        }
        return {"delta": {"tool_calls": [call]}, "finish_reason": "tool_calls"}
    system = "\n".join(m["content"] for m in payload["messages"] if m["role"] == "system")
    return {
        "delta": {"content": f"Contexto recebido: {system}"},
        "finish_reason": "stop",
    }


def _stream(choice: dict, cost: float | None = None) -> httpx.Response:
    reply = {"choices": [choice]}
    usage: dict = {"usage": {"prompt_tokens": 9, "completion_tokens": 4}}
    if cost is not None:
        usage["usage"]["cost"] = cost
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
