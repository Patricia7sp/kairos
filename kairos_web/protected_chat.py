"""Ingresso do Chat protegido, sem composição de produção por padrão."""

import asyncio
import json
import re
import sqlite3
from contextlib import aclosing, suppress
from dataclasses import dataclass
from urllib.parse import urlsplit

from starlette.requests import ClientDisconnect
from starlette.responses import JSONResponse
from starlette.websockets import WebSocketDisconnect

from kairos_integration.protected_chat import (
    ProtectedChatFlow,
    protected_io,
    record_protected_denial,
    valid_session,
)
from kairos_providers._async_cleanup import run_persistent_cleanup
from kairos_state.repositories.chat_approvals import ChatApprovalDecided, ChatApprovalDenied
from kairos_web.chat_transport import interaction_envelope_from_json, interaction_event_to_json
from kairos_web.dashboard_transport import protected_scheme

SUBPROTOCOL = "kairos.chat.v1.protected"
_ROUTE = re.compile(r"/api/chat/sessions/(protected_[^/]*)/tool-approvals/([^/]+)(/status)?")
_ID = re.compile(r"[a-f0-9]{32}")
_MAX_MESSAGE = 16 * 1024
_MESSAGE_FIELDS = frozenset({"type", "protocol", "session_id", "content", "tools"})


@dataclass(frozen=True, slots=True)
class ProtectedChatWeb:
    origin: str
    flow: ProtectedChatFlow

    def __post_init__(self):
        parsed = urlsplit(self.origin)
        if (
            not self.origin.isascii()
            or len(self.origin) > 256
            or parsed.scheme != "https"
            or not parsed.hostname
            or parsed.username is not None
            or parsed.path
            or parsed.query
            or parsed.fragment
            or self.origin != f"https://{parsed.netloc}"
        ):
            raise ValueError("Origem HTTPS protegida inválida.")


def _ingress(request, *, scheme: str, require_origin: bool = True):
    from kairos_web.server import SESSION_COOKIE, TOKEN_HEADER, _application_home, _token_ok

    control = getattr(request.app.state, "protected_chat", None)
    home = control.flow.security_home if isinstance(control, ProtectedChatWeb) else None
    # Sem diário próprio do fluxo, grava no home da aplicação — não no
    # ``$KAIROS_HOME`` do processo, que pode ser outro.
    home = home if home is not None else _application_home(request.app)
    credential = request.cookies.get(SESSION_COOKIE)
    if not (credential and credential.isascii() and _token_ok(credential)):
        record_protected_denial(home, "session_cookie_invalid")
        return 401, "invalid_session_token"
    if (
        protected_scheme(request.scope) != scheme
        or request.headers.getlist(TOKEN_HEADER)
        or "token" in request.query_params
    ):
        record_protected_denial(home, "transport_mismatch")
        return 403, "approval_forbidden"
    if not isinstance(control, ProtectedChatWeb):
        return 503, "unavailable"
    if require_origin and request.headers.getlist("origin") != [control.origin]:
        record_protected_denial(home, "origin_mismatch")
        return 403, "approval_forbidden"
    return 200, control


def _json(body):
    def unique(pairs):
        result = dict(pairs)
        if len(result) != len(pairs):
            raise ValueError("objeto ambíguo")
        return result

    return json.loads(body, object_pairs_hook=unique)


def _response(status, data):
    return JSONResponse(data, status_code=status, headers={"Cache-Control": "no-store"})


async def route_protected_approval(request, call_next):
    match = _ROUTE.fullmatch(request.scope["path"])
    if request.method != "POST" or match is None:
        return None
    session, approval, status_request = match.groups()
    if status_request:
        return await call_next(request)
    # A decisão legada tem parser próprio; o prefixo protegido o contorna.
    return await protected_approval_http(request, session, approval)


async def protected_approval_http(request, session, approval, *, status_request=False):
    status, control = _ingress(request, scheme="https")
    if not isinstance(control, ProtectedChatWeb):
        return _response(status, {"error": control})
    error = "approval_invalid_request" if status_request else "approval_invalid_decision"
    if request.scope.get("query_string") or request.headers.getlist("content-type") != [
        "application/json"
    ]:
        return _response(400, {"error": error})
    try:
        body = bytearray()
        async for chunk in request.stream():
            if len(body) + len(chunk) > 1024:
                return _response(400, {"error": error})
            body.extend(chunk)
        data = _json(body.decode("utf-8"))
        valid = (
            data == {}
            if status_request
            else (
                isinstance(data, dict)
                and data.keys() == {"decision"}
                and data["decision"] in ("allow", "deny")
            )
        )
        if not valid:
            return _response(400, {"error": error})
    except (ClientDisconnect, ValueError, RecursionError):
        return _response(400, {"error": error})
    if not valid_session(session) or not _ID.fullmatch(approval):
        return _response(404, {"error": "approval_not_found"})
    try:
        if status_request:
            return _response(200, await protected_io(control.flow.status, session, approval))
        await protected_io(control.flow.decide, session, approval, data["decision"])
    except ChatApprovalDenied:
        return _response(404, {"error": "approval_not_found"})
    except ChatApprovalDecided:
        return _response(409, {"error": "approval_already_decided"})
    except (OSError, sqlite3.Error, ValueError):
        return _response(503, {"error": "unavailable"})
    return _response(200, {"status": "decided"})


async def _stream(websocket, connection, envelope):
    service = websocket.app.state.interaction_service
    terminal = None
    async with aclosing(service.stream_protected(envelope, connection)) as iterator:
        async for event in iterator:
            payload = interaction_event_to_json(event, conversation_id=envelope.conversation_id)
            if event.kind in ("turn_end", "turn_error"):
                terminal = payload
            else:
                await websocket.send_json(payload)
    if terminal is not None:
        await websocket.send_json(terminal)


def _parse_message(message):
    raw = message.get("text")
    if raw is None or len(raw.encode("utf-8")) > _MAX_MESSAGE:
        raise ValueError("mensagem protegida inválida")
    data = _json(raw)
    if not isinstance(data, dict) or data.keys() - _MESSAGE_FIELDS or data.get("type") != "message":
        raise ValueError("mensagem protegida inválida")
    return interaction_envelope_from_json(data)


async def protected_websocket(websocket):
    status, control = _ingress(websocket, scheme="wss")
    if (
        not isinstance(control, ProtectedChatWeb)
        or websocket.scope["path"] != "/ws/chat"
        or websocket.scope.get("query_string")
        or websocket.scope["subprotocols"] != [SUBPROTOCOL]
    ):
        await websocket.close(4401 if status == 401 else 1008)
        return
    await websocket.accept(subprotocol=SUBPROTOCOL)
    connection = control.flow.connection()
    reader = asyncio.create_task(websocket.receive())
    worker = None
    try:
        while True:
            waiting = (reader,) if worker is None else (reader, worker)
            done, _ = await asyncio.wait(waiting, return_when=asyncio.FIRST_COMPLETED)
            message = reader.result() if reader in done else None
            if message is not None and message["type"] == "websocket.disconnect":
                break
            if worker is not None and worker in done:
                worker.result()
                worker = None
            if message is not None:
                if worker is not None:
                    raise ValueError("turno protegido em execução")
                envelope = _parse_message(message)
                connection.bind(envelope.conversation_id)
                worker = asyncio.create_task(_stream(websocket, connection, envelope))
                reader = asyncio.create_task(websocket.receive())
    except (ChatApprovalDenied, ValueError, TypeError, RecursionError):
        with suppress(OSError, sqlite3.Error):
            await connection.close()
        with suppress(WebSocketDisconnect, OSError, RuntimeError):
            await websocket.close(1008)
    except (WebSocketDisconnect, OSError):
        pass
    finally:

        async def drain():
            with suppress(OSError, sqlite3.Error):
                await connection.close()
            tasks = (reader,) if worker is None else (reader, worker)
            for task in tasks:
                if not task.done():
                    task.cancel()
            await asyncio.gather(*tasks, return_exceptions=True)

        outcome = await run_persistent_cleanup(drain, task_name="kairos-chat-protected-disconnect")
        if outcome.cancellation is not None:
            raise outcome.cancellation
