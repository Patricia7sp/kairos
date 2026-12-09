"""Dashboard dedicado da E1.4b, com ingresso restrito ao catálogo protegido."""

from __future__ import annotations

import asyncio
import logging
import os
import sqlite3
import stat
from contextlib import asynccontextmanager, closing
from hashlib import sha256
from pathlib import Path

import uvicorn
from fastapi import FastAPI, Request, WebSocket
from starlette.responses import HTMLResponse, JSONResponse
from starlette.staticfiles import StaticFiles

from kairos_integration.interaction_service import InteractionService
from kairos_integration.persistence import SQLiteAsyncInteractionPersistence
from kairos_integration.protected_channel import CatalogDestination, SocketProtectedWriter
from kairos_integration.protected_chat import (
    ProtectedBinding,
    ProtectedChatFlow,
)
from kairos_integration.protected_deployment import (
    CATALOG,
    CHANNEL,
    COORDINATOR_UID,
    DATABASE,
    EXECUTOR_UID,
    KEY,
    environment,
)
from kairos_integration.turn_ownership import SQLiteAsyncTurnLeaseBackend
from kairos_providers.composition import build_provider_gateway
from kairos_providers.contracts import ProviderModelRef
from kairos_state.connection import connect
from kairos_state.repositories import MessageRepository, SessionRepository
from kairos_state.repositories.chat_approvals import ChatApprovalLedger
from kairos_web.dashboard_transport import DashboardTransport, private_ipv4, protected_scheme
from kairos_web.protected_chat import (
    ProtectedChatWeb,
    protected_approval_http,
    protected_websocket,
)
from kairos_web.protected_models import ProtectedModels
from kairos_web.protected_models import router as protected_models_router

logger = logging.getLogger(__name__)
WEB_HOME = Path("/opt/data")


def _home() -> Path:
    home = WEB_HOME
    observed = (home / "web-token").lstat()
    if (
        os.environ.get("KAIROS_HOME") != str(home)
        or "KAIROS_WEB_TOKEN" in os.environ
        or os.environ.get("KAIROS_WEB_HTTP_COOKIE_HOST") != "none"
        or not stat.S_ISREG(observed.st_mode)
        or observed.st_uid != COORDINATOR_UID
        or stat.S_IMODE(observed.st_mode) != 0o600
        or not 32 <= observed.st_size <= 256
    ):
        raise PermissionError("Credencial local do coordenador indisponível.")
    return home


def _catalog_flow(
    session: str, filename: str, model: ProviderModelRef, select_model
) -> ProtectedChatFlow:
    ledger = ChatApprovalLedger(DATABASE)
    catalog = ledger.catalog(session)
    if catalog.destination != filename:
        raise PermissionError("Destino configurado diverge do catálogo vinculado.")
    destination = CatalogDestination(catalog.destination, catalog.generation)
    writer = SocketProtectedWriter(CHANNEL, EXECUTOR_UID, ledger, destination)
    return ProtectedChatFlow(
        writer,
        {session: ProtectedBinding(catalog.project, catalog.label, destination, model)},
        select_model=select_model,
    )


def _mount_frontend(app: FastAPI, ui_dir: Path) -> None:
    modules = ui_dir / "js"
    revision = sha256()
    for module in sorted(modules.rglob("*.js")):
        revision.update(module.relative_to(modules).as_posix().encode() + b"\0")
        revision.update(sha256(module.read_bytes()).digest())
    module_url = f"/ui/releases/{revision.hexdigest()[:16]}/js"
    index_html = (ui_dir / "index.html").read_text(encoding="utf-8")
    index_html = index_html.replace('"/ui/js/app.js"', f'"{module_url}/app.js"')

    @app.get("/")
    async def index():
        return HTMLResponse(index_html, headers={"Cache-Control": "no-cache"})

    app.mount(module_url, StaticFiles(directory=modules), name="protected_ui_modules")
    app.mount("/ui", StaticFiles(directory=ui_dir), name="ui")


def protected_dashboard(*, gateway=None) -> DashboardTransport:
    session, filename = environment(COORDINATOR_UID)
    if CATALOG.exists() or KEY.exists():
        raise PermissionError("Coordenador com acesso a recurso exclusivo do executor.")
    home = _home()
    origin = os.environ["KAIROS_E14B_ORIGIN"]
    proxy = os.environ["KAIROS_WEB_PROTECTED_PROXY_IP"]
    if not proxy:
        raise ValueError("Proxy dedicado indisponível.")
    default = ProviderModelRef(os.environ["KAIROS_E14B_PROVIDER"], os.environ["KAIROS_E14B_MODEL"])

    async def model_for_turn() -> ProviderModelRef:
        return await app.state.protected_models.for_turn()

    flow = _catalog_flow(session, filename, default, model_for_turn)
    control = ProtectedChatWeb(origin, flow)

    from kairos_web.server import SESSION_COOKIE, UI_DIR, _token_ok, login, logout

    @asynccontextmanager
    async def lifespan(app):
        with closing(connect(DATABASE)) as connection:
            connection.execute("SELECT 1 FROM chat_write_scopes LIMIT 0")
            provider_gateway = gateway if gateway is not None else build_provider_gateway(home)
            try:
                app.state.protected_models = ProtectedModels(
                    DATABASE, session, default, provider_gateway
                )
                persistence = SQLiteAsyncInteractionPersistence(DATABASE)
                try:
                    app.state.interaction_service = InteractionService(
                        gateway=provider_gateway,
                        resolver=None,
                        context_loader=None,
                        sessions=SessionRepository(connection),
                        messages=MessageRepository(connection),
                        usage=persistence.usage,
                        persistence=persistence,
                        turn_leases=SQLiteAsyncTurnLeaseBackend(DATABASE),
                    )
                    yield
                finally:
                    await persistence.aclose()
            finally:
                await provider_gateway.aclose()

    app = FastAPI(lifespan=lifespan, openapi_url=None)
    app.state.protected_chat = control
    app.include_router(protected_models_router)

    @app.middleware("http")
    async def require_protected_transport(request, call_next):
        if request.url.path != "/api/health" and protected_scheme(request.scope) != "https":
            return JSONResponse({"error": "approval_forbidden"}, status_code=403)
        return await call_next(request)

    @app.get("/api/health")
    async def health():
        if not await asyncio.to_thread(flow.writer.ready):
            return JSONResponse({"status": "unavailable"}, status_code=503)
        return {"status": "ok"}

    @app.post("/api/chat/sessions/{session}/tool-approvals/{approval}")
    async def decide(request: Request, session: str, approval: str):
        return await protected_approval_http(request, session, approval)

    @app.post("/api/chat/sessions/{session}/tool-approvals/{approval}/status")
    async def status(request: Request, session: str, approval: str):
        return await protected_approval_http(request, session, approval, status_request=True)

    @app.get("/api/auth/me")
    async def current_session(request: Request):
        credential = request.cookies.get(SESSION_COOKIE)
        authenticated = bool(credential and credential.isascii() and _token_ok(credential))
        result = {
            "authenticated": authenticated,
            "auth_required": True,
            "user": "kairos" if authenticated else None,
        }
        if authenticated:
            result.update(protected_session=session, protected_models=True)
        return JSONResponse(result, headers={"Cache-Control": "no-store"})

    app.add_api_route("/api/auth/login", login, methods=["POST"])
    app.add_api_route("/api/auth/logout", logout, methods=["POST"])

    @app.websocket("/ws/chat")
    async def chat(websocket: WebSocket):
        await protected_websocket(websocket)

    _mount_frontend(app, UI_DIR)
    return DashboardTransport(app, protected_proxy=proxy, legacy_proxies=proxy)


def main() -> int:
    logging.basicConfig(level=logging.INFO)
    os.umask(0o007)
    try:
        bind_ip = private_ipv4(os.environ["KAIROS_E14B_BIND_IP"], "KAIROS_E14B_BIND_IP")
        if bind_ip == os.environ["KAIROS_WEB_PROTECTED_PROXY_IP"]:
            raise ValueError("Coordenador e proxy exigem endereços distintos.")
        dashboard = protected_dashboard()
        uvicorn.run(dashboard, host=bind_ip, port=8443, proxy_headers=False)
    except (OSError, KeyError, ValueError, sqlite3.Error) as exc:
        logger.error("protected_coordinator_unavailable type=%s", type(exc).__name__)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
