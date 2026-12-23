"""Pandora Astra v0.4 — backend FastAPI + SPA estática servida pelo backend."""
from __future__ import annotations

import asyncio
import contextlib
import shutil
import uuid
from pathlib import Path

from fastapi import FastAPI, HTTPException, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import FileResponse, JSONResponse
from fastapi.staticfiles import StaticFiles

from . import db
from .config import Settings, load_settings
from .routers import (admin, artifacts, auth, billing, builder, conversations,
                      memories, misc, profile, projects)
from .security import SESSION_COOKIE, user_for_token
from .services import automations as automations_service

BASE_DIR = Path(__file__).resolve().parent.parent
FRONTEND_DIR = BASE_DIR / "frontend"
VERSION = "0.5.0"


def create_app(settings: Settings | None = None) -> FastAPI:
    settings = settings or load_settings()
    settings.data_dir.mkdir(parents=True, exist_ok=True)
    settings.storage_dir.mkdir(parents=True, exist_ok=True)
    db.init_db(settings.db_path)

    @contextlib.asynccontextmanager
    async def lifespan(_app):
        # Builder assíncrono: retoma fila e reembolsa jobs órfãos de restart.
        with contextlib.suppress(Exception):
            builder.resume_pending_jobs(settings)
        task = None
        if settings.automation_scheduler:
            async def _scheduler():
                while True:
                    await asyncio.sleep(60)
                    with contextlib.suppress(Exception):
                        await automations_service.run_due(settings)
            task = asyncio.create_task(_scheduler())
        try:
            yield
        finally:
            if task is not None:
                task.cancel()

    app = FastAPI(
        title="Pandora Astra API",
        version=VERSION,
        lifespan=lifespan,
        description="API versionada do Pandora Astra (v0.4: Builder site/código/jogo/documento, preview isolado, automações, capacidades).",
    )
    app.state.settings = settings

    @app.middleware("http")
    async def add_request_id(request: Request, call_next):
        request.state.request_id = uuid.uuid4().hex[:12]
        response = await call_next(request)
        response.headers["X-Request-Id"] = request.state.request_id
        return response

    @app.middleware("http")
    async def maintenance_mode(request: Request, call_next):
        # Manutenção honesta: bloqueia uso comum, preserva health, páginas
        # legais/auth, webhooks e acesso do OWNER (que desliga no painel).
        path = request.url.path
        exempt = (
            path.startswith("/health") or path.startswith("/api/v1/auth")
            or path.startswith("/api/v1/admin") or path.startswith("/api/v1/webhooks")
            or path in {"/", "/entrar", "/login", "/cadastro", "/recuperar-senha",
                        "/redefinir-senha", "/termos", "/privacidade", "/confirmar-email",
                        "/styles.css", "/app.js"}
            or path.startswith("/assets/")
        )
        if not exempt:
            try:
                import json as _json
                row = db.query_one(
                    "SELECT value FROM app_state WHERE key='maintenance_mode'")
                data = _json.loads(row["value"]) if row else {}
            except Exception:
                data = {}
            if data.get("enabled"):
                user = user_for_token(request.cookies.get(SESSION_COOKIE))
                if not user or user["role"] != "OWNER":
                    return JSONResponse(status_code=503, content={"error": {
                        "code": 503,
                        "message": data.get("message") or "Estamos em manutenção programada. Voltamos em breve.",
                        "maintenance": True,
                        "support_email": "usaesuporte@gmail.com",
                    }})
        return await call_next(request)

    @app.exception_handler(HTTPException)
    async def http_error(request: Request, exc: HTTPException):
        return JSONResponse(
            status_code=exc.status_code,
            content={
                "error": {
                    "code": exc.status_code,
                    "message": str(exc.detail),
                    "request_id": getattr(request.state, "request_id", None),
                }
            },
        )

    @app.exception_handler(RequestValidationError)
    async def validation_error(request: Request, exc: RequestValidationError):
        return JSONResponse(
            status_code=422,
            content={
                "error": {
                    "code": 422,
                    "message": "Dados inválidos. Verifique os campos enviados.",
                    "details": [
                        {"field": ".".join(str(p) for p in e["loc"]),
                         "message": e["msg"]}
                        for e in exc.errors()
                    ],
                    "request_id": getattr(request.state, "request_id", None),
                }
            },
        )

    @app.get("/health/live", tags=["health"])
    def health_live():
        return {"status": "ok", "service": "pandora-astra", "version": VERSION}

    @app.get("/health/ready", tags=["health"])
    def health_ready():
        checks = {"database": False, "storage": False}
        try:
            db.query_one("SELECT 1 AS ok")
            checks["database"] = True
        except Exception:
            pass
        try:
            settings.storage_dir.mkdir(parents=True, exist_ok=True)
            usage = shutil.disk_usage(settings.storage_dir)
            checks["storage"] = usage.free > 0
            checks["storage_free_bytes"] = usage.free
        except Exception:
            pass
        ready = checks["database"] and checks["storage"]
        return JSONResponse(
            status_code=200 if ready else 503,
            content={"status": "ready" if ready else "not_ready", "checks": checks},
        )

    app.include_router(auth.router)
    app.include_router(projects.router)
    app.include_router(conversations.router)
    app.include_router(artifacts.router)
    app.include_router(memories.router)
    app.include_router(misc.router)
    app.include_router(builder.router)
    app.include_router(billing.router)
    app.include_router(admin.router)
    app.include_router(profile.router)

    if FRONTEND_DIR.is_dir():
        app.mount(
            "/assets",
            StaticFiles(directory=str(FRONTEND_DIR / "assets")),
            name="assets",
        )

        NO_STORE = {"Cache-Control": "no-store"}

        @app.get("/", include_in_schema=False)
        @app.get("/entrar", include_in_schema=False)
        @app.get("/login", include_in_schema=False)
        @app.get("/cadastro", include_in_schema=False)
        @app.get("/recuperar-senha", include_in_schema=False)
        @app.get("/redefinir-senha", include_in_schema=False)
        @app.get("/planos", include_in_schema=False)
        @app.get("/termos", include_in_schema=False)
        @app.get("/privacidade", include_in_schema=False)
        @app.get("/admin", include_in_schema=False)
        @app.get("/perfil", include_in_schema=False)
        @app.get("/confirmar-email", include_in_schema=False)
        def index():
            return FileResponse(FRONTEND_DIR / "index.html", headers=NO_STORE)

        @app.get("/styles.css", include_in_schema=False)
        def styles():
            return FileResponse(FRONTEND_DIR / "styles.css", media_type="text/css", headers=NO_STORE)

        @app.get("/app.js", include_in_schema=False)
        def script():
            return FileResponse(
                FRONTEND_DIR / "app.js", media_type="application/javascript",
                headers=NO_STORE,
            )

    return app


app = create_app()


if __name__ == "__main__":
    import uvicorn

    cfg = app.state.settings
    uvicorn.run(app, host=cfg.host, port=cfg.port)
