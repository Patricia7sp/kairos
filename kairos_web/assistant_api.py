"""Projeções autenticadas, limitadas à identidade persistida do projeto."""

from __future__ import annotations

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

from kairos_filesystem.contract import FilesystemError
from kairos_state.connection import read_connection, read_schema_version
from kairos_tools.audit_store import AuthorityDenied
from kairos_tools.authorization import WEB_PROJECT_OPERATOR, configured_project_authority

router = APIRouter(prefix="/api/assistant")
_log = logging.getLogger(__name__)
_headers = {"Cache-Control": "no-store"}


def project_authority(request):
    return getattr(request.app.state, "assistant_authority", None) or configured_project_authority()


def browser_operator(request):
    from kairos_web.server import SESSION_COOKIE, _token_ok

    return WEB_PROJECT_OPERATOR if _token_ok(request.cookies.get(SESSION_COOKIE)) else None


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


def project_session_access(request, session_id, *, sharing=False, stopping=False):
    """Revalidar no destino, inclusive para IDs abertos sem passar pelo painel."""
    from kairos_web.server import _application_home

    if session_id.startswith("protected_"):
        return _error(404, "session_not_found"), True
    try:
        path = _application_home(request.app) / "state.db"
        if path.is_file():
            with read_connection(path) as db:
                version = read_schema_version(db)
                if version is not None and version >= 12:
                    binding = db.execute(
                        "SELECT principal_id,project_id FROM runtime_session_projects WHERE session_id=?",
                        (session_id,),
                    ).fetchone()
                else:
                    binding = None
            if binding is not None:
                principal = browser_operator(request)
                denied = JSONResponse(
                    {"error": "session_not_found", "id": session_id},
                    status_code=404,
                    headers=_headers,
                )
                if sharing or principal != binding["principal_id"]:
                    return denied, True
                if stopping:
                    if not trusted_project_origin(request):
                        return _error(403, "invalid_origin"), True
                    return None, True
                authority = project_authority(request)
                if authority is None:
                    return _error(503, "assistant_authority_unavailable"), True
                return (
                    None if _project(authority, principal, binding["project_id"]) else denied
                ), True
    except _authority_errors as exc:
        _log.warning("assistant_session_unavailable", extra={"error_type": type(exc).__name__})
        return _error(503, "assistant_authority_unavailable"), True
    return None, False


def visible_session_projects(request):
    principal = browser_operator(request)
    try:
        authority = project_authority(request)
        if principal is not None and authority is not None:
            return principal, [entry["id"] for entry in authority.assistant_projects(principal)]
    except _authority_errors as exc:
        _log.warning("assistant_authority_unavailable", extra={"error_type": type(exc).__name__})
    return None, []


def _error(status, kind):
    return JSONResponse({"error": kind}, status_code=status, headers=_headers)


def _project(authority, principal, project_id):
    return next(iter(authority.assistant_projects(principal, project_id)), None)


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


_authority_errors = (AuthorityDenied, FilesystemError, OSError, sqlite3.Error, ValueError)


@router.get("/projects")
def list_projects(request: Request):
    principal = browser_operator(request)
    if principal is None:
        return _error(401, "invalid_session_token")
    try:
        authority = project_authority(request)
        if authority is not None:
            return JSONResponse(
                {
                    "projects": authority.assistant_projects(principal),
                    "linked_session_creation_available": _configured_origin() is not None,
                },
                headers=_headers,
            )
    except _authority_errors as exc:
        _log.warning("assistant_authority_unavailable", extra={"error_type": type(exc).__name__})
    return _error(503, "assistant_authority_unavailable")


@router.get("/projects/{project_id}/revisions")
def project_revisions(project_id: str, request: Request):
    principal = browser_operator(request)
    if principal is None:
        return _error(401, "invalid_session_token")
    try:
        authority = project_authority(request)
        if authority is not None:
            if _project(authority, principal, project_id) is None:
                return _error(404, "project_not_found")
            revisions = authority.runtime_projects(principal, project_id)
            if _project(authority, principal, project_id) is not None:
                return JSONResponse({"revisions": revisions}, headers=_headers)
            return _error(404, "project_not_found")
    except _authority_errors as exc:
        _log.warning("assistant_authority_unavailable", extra={"error_type": type(exc).__name__})
    return _error(503, "assistant_authority_unavailable")


@router.get("/projects/{project_id}/overview")
def overview(
    project_id: str,
    request: Request,
    *,
    day: str | None = None,
    time_zone: str = "UTC",
    cursor: str | None = None,
    limit: int = 25,
):
    from kairos_web.server import _application_home

    principal = browser_operator(request)
    if principal is None:
        return _error(401, "invalid_session_token")
    try:
        authority = project_authority(request)
        if authority is None:
            return _error(503, "assistant_authority_unavailable")
        project = _project(authority, principal, project_id)
        if project is None:
            return _error(404, "project_not_found")
        try:
            start, end = _period(day, time_zone)
            scope = [principal, project_id, start.isoformat(), end.isoformat(), time_zone]
            after = _decode_cursor(cursor, scope)
        except (ZoneInfoNotFoundError, ValueError, OverflowError):
            return _error(422, "invalid_assistant_query")
        try:
            runtime = _runtime_source(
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
        if _project(authority, principal, project_id) is None:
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
def project_session(project_id: str, session_id: str, request: Request):
    from kairos_web.server import _application_home

    principal = browser_operator(request)
    if principal is None:
        return _error(401, "invalid_session_token")
    try:
        authority = project_authority(request)
        if authority is None:
            return _error(503, "assistant_authority_unavailable")
        if _project(authority, principal, project_id) is None:
            return _error(404, "project_not_found")
        with read_connection(_application_home(request.app) / "state.db") as db:
            found = db.execute(
                "SELECT 1 FROM runtime_session_projects WHERE principal_id=? AND project_id=? AND session_id=?",
                (principal, project_id, session_id),
            ).fetchone()
        if found and _project(authority, principal, project_id) is not None:
            return RedirectResponse(
                f"/#/runtime?session={quote(session_id, safe='')}", headers=_headers
            )
        return _error(404, "project_not_found")
    except _authority_errors as exc:
        _log.warning("assistant_session_unavailable", extra={"error_type": type(exc).__name__})
        return _error(503, "assistant_source_unavailable")
