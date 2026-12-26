"""Projeções autenticadas, limitadas à identidade persistida do projeto."""

from __future__ import annotations

import asyncio
import hashlib
import hmac
import json
import logging
import sqlite3
from base64 import urlsafe_b64decode, urlsafe_b64encode
from datetime import UTC, date, datetime, time, timedelta
from urllib.parse import quote, urlsplit
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from fastapi import APIRouter, Request
from fastapi.responses import JSONResponse, RedirectResponse

from kairos_runtime import RuntimeErrorInfo
from kairos_state.connection import read_connection, read_schema_version
from kairos_tools.authorization import WEB_PROJECT_OPERATOR
from kairos_web.runtime_api import _client

router = APIRouter(prefix="/api/assistant")
_log = logging.getLogger(__name__)
_headers = {"Cache-Control": "no-store"}


async def browser_operator(request):
    from kairos_web.server import SESSION_COOKIE, credential_ok

    credential = request.cookies.get(SESSION_COOKIE)
    return (
        WEB_PROJECT_OPERATOR
        if await asyncio.to_thread(credential_ok, request, credential)
        else None
    )


def _configured_origin():
    import os

    origin = os.environ.get("KAIROS_ASSISTANT_ORIGIN", "")
    try:
        configured = urlsplit(origin)
    except ValueError:
        return None
    if (
        configured.scheme == "https"
        and bool(configured.hostname)
        and configured.username is None
        and not (configured.path or configured.query or configured.fragment)
    ):
        return origin
    return None


def trusted_project_origin(request):
    origin = _configured_origin()
    return origin is not None and request.headers.getlist("origin") == [origin]


def _session_binding(request, session_id):
    from kairos_web.server import _application_home

    path = _application_home(request.app) / "state.db"
    if not path.is_file():
        return None
    with read_connection(path) as db:
        version = read_schema_version(db)
        if version is not None and version >= 12:
            return db.execute(
                "SELECT principal_id,project_id FROM runtime_session_projects WHERE session_id=?",
                (session_id,),
            ).fetchone()
    return None


async def project_session_access(request, session_id, *, sharing=False, stopping=False):
    """Revalidar no destino, inclusive para IDs abertos sem passar pelo painel."""
    if session_id.startswith("protected_"):
        return _error(404, "session_not_found"), True
    try:
        binding = await asyncio.to_thread(_session_binding, request, session_id)
        if binding is None:
            return None, False
        denied = JSONResponse(
            {"error": "session_not_found", "id": session_id},
            status_code=404,
            headers=_headers,
        )
        if sharing:
            return denied, True
        if await browser_operator(request) != binding["principal_id"]:
            await _read_denied(request, "session")
            return denied, True
        if stopping:
            if trusted_project_origin(request):
                return None, True
            return await _untrusted_origin(request), True
        if await _project(request, binding["project_id"]):
            return None, True
        await _read_denied(request, "session")
        return denied, True
    except _authority_errors as exc:
        _log.warning("assistant_session_unavailable", extra={"error_type": type(exc).__name__})
        return _error(503, "assistant_authority_unavailable"), True


async def visible_session_projects(request):
    principal = await browser_operator(request)
    try:
        if principal is not None:
            projects = await _client(request).assistant_projects()
            return principal, [entry["id"] for entry in projects]
    except _authority_errors as exc:
        _log.warning("assistant_authority_unavailable", extra={"error_type": type(exc).__name__})
    return None, []


async def _read_denied(request, surface):
    """Evento E1.6 global da recusa de leitura, gravado fora do laço de eventos."""
    from kairos_security.events import emit_security_event
    from kairos_web.server import _application_home

    await asyncio.to_thread(
        emit_security_event,
        "assistant.project_denied",
        result="denied",
        reason="read_refused",
        target_ref=f"assistant:{surface}",
        home=_application_home(request.app),
    )


async def _browser_session_required(request):
    from kairos_web.auth_events import record_auth_denied

    await record_auth_denied(request, "browser_session_required")
    return _error(401, "invalid_session_token")


async def _untrusted_origin(request):
    from kairos_web.auth_events import record_auth_denied

    await record_auth_denied(request, "origin_mismatch")
    return _error(403, "invalid_origin")


def _error(status, kind):
    return JSONResponse({"error": kind}, status_code=status, headers=_headers)


async def _project(request, project_id):
    projects = await _client(request).assistant_projects(project_id)
    return next(iter(projects), None)


def _period(day, time_zone):
    zone = ZoneInfo(time_zone)
    chosen = date.fromisoformat(day) if day is not None else datetime.now(zone).date()
    start = datetime.combine(chosen, time.min, zone).astimezone(UTC)
    end = datetime.combine(chosen + timedelta(days=1), time.min, zone).astimezone(UTC)
    return start, end


def _sign(data):
    from kairos_web.server import SESSION_TOKEN

    return hmac.digest(SESSION_TOKEN.encode(), b"assistant-cursor\0" + data, hashlib.sha256)


def _cursor(scope, row):
    token = json.dumps([scope, row["created_at"], row["id"]], separators=(",", ":")).encode()
    return urlsafe_b64encode(_sign(token) + token).decode("ascii")


def _decode_cursor(encoded, scope):
    if encoded is None:
        return None, None
    if len(encoded) > 2048:
        raise ValueError("cursor inválido")
    value = urlsafe_b64decode(encoded.encode("ascii"))
    tag, data = value[:32], value[32:]
    if not hmac.compare_digest(_sign(data), tag):
        raise ValueError("cursor inválido")
    expected, created, turn = json.loads(data)
    if expected != scope or type(created) not in (int, float) or not isinstance(turn, str):
        raise ValueError("cursor inválido")
    return created, turn


_TURNS = """
    FROM runtime_turns t JOIN runtime_session_projects p USING(session_id)
    JOIN runtime_sessions s USING(session_id)
    LEFT JOIN runtime_tasks task ON task.turn_id=t.id AND task.session_id=t.session_id
        AND task.principal_id=p.principal_id AND task.project_id=p.project_id
        AND task.revision=p.revision
    WHERE p.principal_id=? AND p.project_id=?
    AND (t.state NOT IN ('completed','failed','cancelled','interrupted')
         OR (t.state='interrupted' AND t.inactive_confirmed_at IS NULL)
         OR (t.updated_at>=? AND t.updated_at<?))
"""


def _timestamp(value):
    return datetime.fromtimestamp(value, UTC).isoformat()


def _runtime_source(db_path, principal, project, start, end, *, scope, after, limit):
    params = (principal, project, start.timestamp(), end.timestamp())
    with read_connection(db_path) as db:
        db.execute("BEGIN")
        counts = db.execute(
            "SELECT t.state,COUNT(*) AS total,MAX(t.updated_at) AS updated "
            + _TURNS
            + " GROUP BY t.state",
            params,
        ).fetchall()
        rows = db.execute(
            "SELECT t.id,t.session_id,t.state,t.created_at,t.updated_at,t.inactive_confirmed_at,"
            "s.runtime_kind,s.sandbox_profile,t.send_state,task.id AS task_id,task.parent_id "
            + _TURNS
            + " AND (? IS NULL OR (t.created_at,t.id)<(?,?)) ORDER BY t.created_at DESC,t.id DESC LIMIT ?",
            (*params, after[0], *after, limit + 1),
        ).fetchall()
    timestamp = max((row["updated"] for row in counts), default=None)
    project_path = quote(project, safe="")
    items = [
        {
            "id": row["id"],
            "session_id": row["session_id"],
            "state": row["state"],
            "profile": row["sandbox_profile"],
            "runtime": row["runtime_kind"],
            "created_at": _timestamp(row["created_at"]),
            "updated_at": _timestamp(row["updated_at"]),
            "activity_unconfirmed": row["state"] == "interrupted"
            and row["inactive_confirmed_at"] is None,
            "cost": {"status": "unknown"},
            "href": f"/api/assistant/projects/{project_path}/sessions/{quote(row['session_id'], safe='')}",
            **(
                {
                    "task": {
                        "id": row["task_id"],
                        "parent_id": row["parent_id"],
                        "dispatch_unavailable": row["send_state"] == "not_sent",
                    }
                }
                if row["task_id"] is not None
                else {}
            ),
        }
        for row in rows[:limit]
    ]
    return {
        "status": "available" if counts else "empty",
        "updated_at": _timestamp(timestamp) if timestamp is not None else None,
        "coverage": "bound_runtime_sessions_only",
        "items": items,
        "counts": {row["state"]: row["total"] for row in counts},
        "next_cursor": _cursor(scope, rows[limit - 1]) if len(rows) > limit else None,
    }


def _unavailable(reason):
    return {"status": "unavailable", "updated_at": None, "items": [], "reason": reason}


_authority_errors = (RuntimeErrorInfo, OSError, sqlite3.Error, ValueError)


@router.get("/projects")
async def list_projects(request: Request):
    principal = await browser_operator(request)
    if principal is None:
        return await _browser_session_required(request)
    try:
        return JSONResponse(
            {
                "projects": await _client(request).assistant_projects(),
                "linked_session_creation_available": _configured_origin() is not None,
            },
            headers=_headers,
        )
    except _authority_errors as exc:
        _log.warning("assistant_authority_unavailable", extra={"error_type": type(exc).__name__})
    return _error(503, "assistant_authority_unavailable")


@router.get("/projects/{project_id}/revisions")
async def project_revisions(project_id: str, request: Request):
    principal = await browser_operator(request)
    if principal is None:
        return await _browser_session_required(request)
    try:
        revisions = await _client(request).assistant_revisions(project_id)
        return JSONResponse({"revisions": revisions}, headers=_headers)
    except _authority_errors as exc:
        if isinstance(exc, RuntimeErrorInfo) and exc.code == "project_not_found":
            await _read_denied(request, "revisions")
            return _error(404, "project_not_found")
        _log.warning("assistant_authority_unavailable", extra={"error_type": type(exc).__name__})
    return _error(503, "assistant_authority_unavailable")


@router.get("/projects/{project_id}/overview")
async def overview(
    project_id: str,
    request: Request,
    *,
    day: str | None = None,
    time_zone: str = "UTC",
    cursor: str | None = None,
    limit: int = 25,
):
    from kairos_web.server import _application_home

    principal = await browser_operator(request)
    if principal is None:
        return await _browser_session_required(request)
    try:
        project = await _project(request, project_id)
        if project is None:
            await _read_denied(request, "overview")
            return _error(404, "project_not_found")
        try:
            start, end = _period(day, time_zone)
            scope = [principal, project_id, start.isoformat(), end.isoformat(), time_zone]
            after = _decode_cursor(cursor, scope)
        except (ZoneInfoNotFoundError, ValueError, OverflowError):
            return _error(422, "invalid_assistant_query")
        try:
            runtime = await asyncio.to_thread(
                _runtime_source,
                _application_home(request.app) / "state.db",
                principal,
                project_id,
                start,
                end,
                scope=scope,
                after=after,
                limit=max(1, min(limit, 100)),
            )
        except (OSError, sqlite3.Error, ValueError, OverflowError) as exc:
            _log.warning(
                "assistant_source_unavailable",
                extra={"source": "runtime", "error_type": type(exc).__name__},
            )
            runtime = _unavailable("source_unavailable")
        if await _project(request, project_id) is None:
            await _read_denied(request, "overview")
            return _error(404, "project_not_found")
        return JSONResponse(
            {
                "schema_version": 1,
                "project": project,
                "period": {
                    "from": start.isoformat(),
                    "until": end.isoformat(),
                    "time_zone": time_zone,
                },
                "generated_at": datetime.now(UTC).isoformat(),
                "sources": {
                    "runtime": runtime,
                    "audit": _unavailable("source_not_integrated"),
                    "cron": _unavailable("source_not_integrated"),
                },
            },
            headers=_headers,
        )
    except _authority_errors as exc:
        _log.warning("assistant_authority_unavailable", extra={"error_type": type(exc).__name__})
        return _error(503, "assistant_authority_unavailable")


@router.get("/projects/{project_id}/sessions/{session_id}")
async def project_session(project_id: str, session_id: str, request: Request):
    principal = await browser_operator(request)
    if principal is None:
        return await _browser_session_required(request)
    try:
        if await _project(request, project_id) is None:
            await _read_denied(request, "session")
            return _error(404, "project_not_found")
        binding = await asyncio.to_thread(_session_binding, request, session_id)
        if (
            binding is not None
            and (binding["principal_id"], binding["project_id"]) == (principal, project_id)
            and await _project(request, project_id) is not None
        ):
            return RedirectResponse(
                f"/#/runtime?session={quote(session_id, safe='')}", headers=_headers
            )
        await _read_denied(request, "session")
        return _error(404, "project_not_found")
    except _authority_errors as exc:
        _log.warning("assistant_session_unavailable", extra={"error_type": type(exc).__name__})
        return _error(503, "assistant_source_unavailable")
