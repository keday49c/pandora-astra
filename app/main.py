"""Pandora Astra v0.2 — backend FastAPI + SPA estática servida pelo backend."""
from __future__ import annotations

import shutil
import uuid
from pathlib import Path

from fastapi import FastAPI, HTTPException, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import FileResponse, JSONResponse
from fastapi.staticfiles import StaticFiles

from . import db
from .config import Settings, load_settings
from .routers import auth, conversations, misc, projects

BASE_DIR = Path(__file__).resolve().parent.parent
FRONTEND_DIR = BASE_DIR / "frontend"
VERSION = "0.2.2"


def create_app(settings: Settings | None = None) -> FastAPI:
    settings = settings or load_settings()
    settings.data_dir.mkdir(parents=True, exist_ok=True)
    settings.storage_dir.mkdir(parents=True, exist_ok=True)
    db.init_db(settings.db_path)

    app = FastAPI(
        title="Pandora Astra API",
        version=VERSION,
        description="API versionada do Pandora Astra (fatia vertical v0.1+v0.2).",
    )
    app.state.settings = settings

    @app.middleware("http")
    async def add_request_id(request: Request, call_next):
        request.state.request_id = uuid.uuid4().hex[:12]
        response = await call_next(request)
        response.headers["X-Request-Id"] = request.state.request_id
        return response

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
    app.include_router(misc.router)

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
