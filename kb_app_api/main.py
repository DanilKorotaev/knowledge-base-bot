"""
Точка входа KB App API (iOS).

Запуск локально из корня репозитория knowledge-base-bot::

    export KB_APP_API_TOKEN=secret
    export DB_TYPE=sqlite DB_FILE=/tmp/kb_test.db
    PYTHONPATH=. uvicorn kb_app_api.main:app --host 0.0.0.0 --port 8091

Docker: ``docker compose up kb-app-api`` (см. ``kb-app-api/README.md``).

Auth: ``POST /api/auth/register|login|refresh`` (JWT). Shared Bearer removed.
"""
from __future__ import annotations

import logging
import sys
from pathlib import Path

_ROOT = Path(__file__).resolve().parent.parent
if str(_ROOT) not in sys.path:
    sys.path.insert(0, str(_ROOT))

from contextlib import asynccontextmanager

from fastapi import FastAPI
from fastapi.exceptions import RequestValidationError
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import RedirectResponse
from fastapi.staticfiles import StaticFiles
from starlette.exceptions import HTTPException as StarletteHTTPException

from kb_app_api.client_metadata_middleware import ClientMetadataMiddleware
from kb_app_api.errors import APIError, api_error_handler, validation_error_handler
from kb_app_api.metrics import setup_metrics
from kb_app_api.ingress.routes import router as ingress_router
from kb_app_api.routes import (
    admin_users,
    crash_logs,
    attachments,
    auth,
    boards,
    capabilities,
    devices,
    files,
    health,
    health_sync,
    jobs,
    me,
    messages,
    notifications,
    remote_ui,
    sessions,
    share,
    storage,
    ui_events,
    voice,
)

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s - %(name)s - %(levelname)s - %(message)s",
)
logger = logging.getLogger("kb_app_api")


@asynccontextmanager
async def lifespan(_: FastAPI):
    from kb_app_api.auth_service import maybe_bootstrap_admin
    from kb_app_api.ingress.schema import ensure_ingress_schema
    from kb_app_api.notifications.schema import ensure_notifications_schema
    from utils.db_helpers import close_db, get_db

    db = await get_db()
    logger.info("KB App API: база данных готова")
    try:
        await maybe_bootstrap_admin(db)
    except Exception:
        logger.exception("Bootstrap admin failed")
    try:
        await ensure_ingress_schema()
    except Exception:
        logger.exception("Ingress schema init failed")
    try:
        await ensure_notifications_schema()
    except Exception:
        logger.exception("Notifications schema init failed")
    yield
    await close_db()


app = FastAPI(
    title="KB App API",
    description="Бэкенд для iOS (контракт KB_APP_API_CONTRACT.md)",
    version="0.1.0",
    lifespan=lifespan,
)

app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)
app.add_middleware(ClientMetadataMiddleware)

app.add_exception_handler(APIError, api_error_handler)
app.add_exception_handler(RequestValidationError, validation_error_handler)

setup_metrics(app)

app.include_router(health.router)
app.include_router(share.router)
app.include_router(auth.router, prefix="/api")
app.include_router(admin_users.router, prefix="/api")
app.include_router(crash_logs.router, prefix="/api")
app.include_router(capabilities.router, prefix="/api")
app.include_router(sessions.router, prefix="/api")
app.include_router(storage.router, prefix="/api")
app.include_router(storage.admin_router, prefix="/api")
app.include_router(messages.router, prefix="/api")
app.include_router(ui_events.router, prefix="/api")
app.include_router(attachments.router, prefix="/api")
app.include_router(voice.router, prefix="/api")
app.include_router(files.router, prefix="/api")
app.include_router(devices.router, prefix="/api")
app.include_router(me.router, prefix="/api")
app.include_router(notifications.router, prefix="/api")
app.include_router(health_sync.router, prefix="/api")
app.include_router(boards.router, prefix="/api")
app.include_router(jobs.router, prefix="/api")
app.include_router(remote_ui.router, prefix="/api")
app.include_router(ingress_router, prefix="/api")

_ADMIN_WEB = _ROOT / "admin-web"
if _ADMIN_WEB.is_dir():

    @app.get("/admin")
    async def admin_redirect() -> RedirectResponse:
        return RedirectResponse(url="/admin/", status_code=307)

    app.mount(
        "/admin",
        StaticFiles(directory=str(_ADMIN_WEB), html=True),
        name="admin-web",
    )

_CONNECT_WEB = _ROOT / "connect-web"
if _CONNECT_WEB.is_dir():

    @app.get("/connect")
    async def connect_redirect() -> RedirectResponse:
        return RedirectResponse(url="/connect/", status_code=307)

    app.mount(
        "/connect",
        StaticFiles(directory=str(_CONNECT_WEB), html=True),
        name="connect-web",
    )


class _SpaFiles(StaticFiles):
    """Serve the built web client and fall back to index.html for its routes."""

    async def get_response(self, path: str, scope):
        try:
            response = await super().get_response(path, scope)
        except StarletteHTTPException as exc:
            if exc.status_code != 404:
                raise
            response = await super().get_response("index.html", scope)
        if path == "index.html" or path == "" or str(getattr(response, "media_type", "")).startswith("text/html"):
            response.headers["Cache-Control"] = "no-store"
        return response


_WEB_DIST = _ROOT / "web" / "dist"
if _WEB_DIST.is_dir():

    @app.get("/app")
    async def app_redirect() -> RedirectResponse:
        return RedirectResponse(url="/app/", status_code=307)

    app.mount("/app", _SpaFiles(directory=str(_WEB_DIST), html=True), name="kb-web")


if __name__ == "__main__":
    import os

    import uvicorn

    port = int(os.getenv("PORT", "8091"))
    host = os.getenv("HOST", "0.0.0.0")
    uvicorn.run("kb_app_api.main:app", host=host, port=port, reload=False)