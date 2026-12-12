"""Evento `auth.denied` das recusas de autenticação/autorização HTTP e WebSocket.

O evento é global (sem credencial não há sessão a correlacionar) e entra na
cota e no orçamento anônimos do diário de segurança: rajadas viram
`suppressed` com resumo agregado. Nunca registra credencial, cabeçalho,
cookie, IP nem o caminho bruto — só o template da rota e um motivo do
catálogo. A gravação roda fora do laço de eventos e não altera a resposta.
"""

from __future__ import annotations

import asyncio
import logging
import re

from starlette.routing import Match

__all__ = ["record_auth_denied", "route_ref"]

_log = logging.getLogger(__name__)

_UNSAFE = re.compile(r"[^A-Za-z0-9_.-]")
_PARAMETER = re.compile(r"\{([A-Za-z_][A-Za-z0-9_]*)(?::[^}]*)?\}")


def _template_ref(template: str) -> str:
    segments = [
        _PARAMETER.sub(lambda match: "-" + match[1], segment)
        for segment in template.strip("/").split("/")
        if segment
    ]
    reference = _UNSAFE.sub("_", ".".join(segments))[:64].strip(".")
    return f"route:{reference}" if reference else "route:root"


def _match(route, scope):
    try:
        return route.matches(scope)
    except (KeyError, ValueError, TypeError, AttributeError):
        return Match.NONE, {}


def _included(route) -> list:
    # Routers incluídos (FastAPI ≥ 0.140) não expõem ``path``; as rotas
    # efetivas ficam em ``effective_candidates``. Sem isso, o template some e
    # o alvo cai em ``route:unmatched`` — nunca no caminho bruto.
    candidates = getattr(route, "effective_candidates", None)
    try:
        return list(candidates()) if callable(candidates) else []
    except (TypeError, ValueError, AttributeError):
        return []


def _template(route, scope) -> tuple[Match, str | None]:
    match, child = _match(route, scope)
    if match is Match.NONE:
        return match, None
    chosen = child.get("route") if isinstance(child, dict) else None
    path = getattr(chosen, "path", None) or getattr(route, "path", None)
    if path:
        return match, path
    best: tuple[Match, str | None] = (Match.NONE, None)
    for candidate in _included(route):
        candidate_match, _ = _match(candidate, scope)
        if candidate_match is Match.FULL:
            return Match.FULL, getattr(candidate, "path", None)
        if candidate_match is Match.PARTIAL and best[0] is Match.NONE:
            best = (Match.PARTIAL, getattr(candidate, "path", None))
    return best


def route_ref(app, scope) -> str:
    """Template da rota que atenderia o escopo; ``route:unmatched`` se nenhuma.

    O coringa da SPA (``{...:path}``) também conta como não encontrada: o
    template não diz nada e o valor capturado seria o caminho bruto.
    """
    partial = None
    for route in getattr(app.router, "routes", ()):
        match, path = _template(route, scope)
        if not path or ":path}" in path:
            continue
        if match is Match.FULL:
            return _template_ref(path)
        if match is Match.PARTIAL and partial is None:
            partial = path
    return _template_ref(partial) if partial is not None else "route:unmatched"


def _emit(home, reason: str, target: str) -> None:
    from kairos_security.events import emit_security_event

    emit_security_event("auth.denied", result="denied", reason=reason, target_ref=target, home=home)


async def record_auth_denied(connection, reason: str) -> None:
    """Grava a recusa sem bloquear o laço. **Nunca levanta.**

    Qualquer falha aqui (resolução da rota, thread, diário) vira uma linha no
    log operacional só com o tipo da exceção; a resposta 401/403/4401 do
    chamador sai idêntica.
    """
    try:
        from kairos_web.server import _application_home

        app = connection.app
        target = route_ref(app, connection.scope)
        await asyncio.to_thread(_emit, _application_home(app), reason, target)
    except asyncio.CancelledError:
        raise
    except Exception as exc:  # noqa: BLE001
        # DELIBERADO: o evento é evidência, não parte da decisão de acesso.
        # A mensagem da exceção pode carregar dados da requisição; só o tipo sai.
        _log.warning(
            "auth_denied_record_failed reason=%s error_type=%s", reason, type(exc).__name__
        )
