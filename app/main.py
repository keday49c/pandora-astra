"""Pandora Astra v0.6 — backend FastAPI + SPA estática servida pelo backend."""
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
from .routers import (admin, artifacts, auth, billing, builder, conversations, google_auth,
                      design, downloads, executable, extensions, flow, guest, images, local_ai,
                      media, memories, mfa, misc, music, notifications, office,
                      openhands, profile, projects, quality, research,
                      sandbox, studio3d, workspaces)
from .security import SESSION_COOKIE, user_for_token
from .services import ai as ai_service
from .services import alerts as alerts_service
from .services import automations as automations_service
from .services import executable as executable_service
from .services import image_gen as image_gen_service
from .services.observability import ObservabilityMiddleware

BASE_DIR = Path(__file__).resolve().parent.parent
FRONTEND_DIR = BASE_DIR / "frontend"
VERSION = "0.7.3"


def create_app(settings: Settings | None = None) -> FastAPI:
    settings = settings or load_settings()
    settings.data_dir.mkdir(parents=True, exist_ok=True)
    settings.storage_dir.mkdir(parents=True, exist_ok=True)
    db.init_db(settings.db_path)

    @contextlib.asynccontextmanager
    async def lifespan(_app):
        # Builder assíncrono: retoma fila e reembolsa jobs órfãos de restart.
        for resume in (builder.resume_pending_jobs,
                       openhands.resume_pending_jobs,
                       image_gen_service.resume_pending_image_jobs,
                       media.resume_pending_video_jobs,
                       flow.resume_pending_flow_jobs,
                       executable_service.resume_pending_executable_jobs):
            with contextlib.suppress(Exception):
                resume(settings)
        # Token IMDS pré-aquecido: 1ª mensagem sem cold start de auth.
        with contextlib.suppress(Exception):
            await ai_service.warm_auth(settings)
        task = None
        if settings.automation_scheduler:
            async def _scheduler():
                while True:
                    await asyncio.sleep(60)
                    with contextlib.suppress(Exception):
                        await automations_service.run_due(settings)
                    with contextlib.suppress(Exception):
                        flow.run_due_flows(settings)
                    # Alertas externos: avalia erro repetido/jobs/
                    # disco/GPU, registra e despacha e-mail deduplicado
                    # para usaesuporte@gmail.com (status honesto).
                    with contextlib.suppress(Exception):
                        await asyncio.to_thread(
                            alerts_service.evaluate_and_notify, settings)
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
        docs_url=None,
        redoc_url=None,
        openapi_url=None,
        description="API versionada do Pandora Astra (v0.6: Builder, imagem SDXL, vídeo/voz, design, música, 3D, pesquisa, flows, office, notificações e executáveis).",
    )
    app.state.settings = settings
    app.add_middleware(ObservabilityMiddleware)

    @app.middleware("http")
    async def security_and_csrf(request: Request, call_next):
        request.state.request_id = uuid.uuid4().hex[:12]
        path = request.url.path
        # CSRF: mutação autenticada por cookie exige header customizado
        # (impossível em form cross-site) ou Origin do mesmo host.
        # Webhooks/reconciliação usam assinatura/token próprios.
        if (
            request.method in {"POST", "PUT", "PATCH", "DELETE"}
            and path.startswith("/api/")
            and not path.startswith("/api/v1/webhooks/")
            and (request.cookies.get(SESSION_COOKIE)
                 or request.cookies.get(guest.GUEST_COOKIE))
            and not request.headers.get("x-billing-token")
        ):
            origin = request.headers.get("origin", "")
            origin_host = origin.split("://", 1)[-1].split("/", 1)[0] if origin else ""
            if (
                (origin_host and origin_host != request.headers.get("host", ""))
                or request.headers.get("sec-fetch-site") == "cross-site"
            ):
                response = JSONResponse(status_code=403, content={"error": {
                    "code": 403, "message": "Requisição bloqueada por proteção CSRF.",
                    "request_id": request.state.request_id}})
                response.headers["X-Request-Id"] = request.state.request_id
                return response
        response = await call_next(request)
        response.headers["X-Request-Id"] = request.state.request_id
        response.headers.setdefault("X-Content-Type-Options", "nosniff")
        response.headers.setdefault("X-Frame-Options", "DENY")
        response.headers.setdefault("Referrer-Policy", "same-origin")
        response.headers.setdefault(
            "Permissions-Policy", "camera=(self), microphone=(self), geolocation=()")
        if request.url.scheme == "https" or request.headers.get(
                "x-forwarded-proto") == "https":
            response.headers.setdefault(
                "Strict-Transport-Security", "max-age=31536000; includeSubDomains")
        if "text/html" in response.headers.get("content-type", "") and not path.startswith(
                "/api/v1/projects/"):
            response.headers.setdefault(
                "Content-Security-Policy",
                "default-src 'self'; script-src 'self'; style-src 'self' 'unsafe-inline'; "
                "img-src 'self' data: blob:; media-src 'self' blob:; "
                "connect-src 'self'; font-src 'self'; worker-src 'self'; "
                "manifest-src 'self'; frame-ancestors 'none'; "
                "base-uri 'self'; form-action 'self'")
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
                        "/verificar-email",
                        "/styles.css", "/app.js", "/openhands.css", "/openhands.js",
                        "/voice-mode.css", "/voice-mode.js",
                        "/baixar", "/baixar.js",
                        "/manifest.webmanifest",
                        "/sw.js", "/offline.html"}
            or path.startswith("/assets/")
            or path.startswith("/api/v1/downloads")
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
                        "message": data.get("message") or "Estamos em manutenção programada.",
                        "maintenance": True,
                        "support_email": "usaesuporte@gmail.com",
                    }})
        return await call_next(request)

    @app.exception_handler(HTTPException)
    async def http_error(request: Request, exc: HTTPException):
        detail = exc.detail
        content = {"error": {
            "code": exc.status_code,
            "message": (detail.get("message", "")
                        if isinstance(detail, dict) else str(detail)),
            "request_id": getattr(request.state, "request_id", None)}}
        if isinstance(detail, dict) and detail.get("code"):
            content["error"]["error_code"] = detail["code"]
        return JSONResponse(status_code=exc.status_code, content=content,
                            headers=getattr(exc, "headers", None))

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
        except Exception:
            pass
        ready = checks["database"] and checks["storage"]
        return JSONResponse(
            status_code=200 if ready else 503,
            content={"status": "ready" if ready else "not_ready", "checks": checks},
        )

    app.include_router(auth.router)
    app.include_router(google_auth.router)
    app.include_router(guest.router)
    app.include_router(projects.router)
    app.include_router(conversations.router)
    app.include_router(artifacts.router)
    app.include_router(memories.router)
    app.include_router(misc.router)
    app.include_router(builder.router)
    app.include_router(openhands.router)
    app.include_router(billing.router)
    app.include_router(admin.router)
    app.include_router(profile.router)
    app.include_router(images.router)
    app.include_router(office.router)
    app.include_router(media.router)
    app.include_router(flow.router)
    app.include_router(design.router)
    app.include_router(downloads.router)
    app.include_router(executable.router)
    app.include_router(music.router)
    app.include_router(notifications.router)
    app.include_router(research.router)
    app.include_router(sandbox.router)
    app.include_router(studio3d.router)
    app.include_router(workspaces.router)
    app.include_router(local_ai.router)
    app.include_router(extensions.router)
    app.include_router(mfa.router)
    app.include_router(quality.router)
    app.include_router(quality.observability_router)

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
        @app.get("/verificar-email", include_in_schema=False)
        def index():
            return FileResponse(FRONTEND_DIR / "index.html", headers=NO_STORE)

        @app.get("/baixar", include_in_schema=False)
        def baixar():
            return FileResponse(FRONTEND_DIR / "baixar.html", headers=NO_STORE)

        @app.get("/baixar.js", include_in_schema=False)
        def baixar_js():
            return FileResponse(
                FRONTEND_DIR / "baixar.js",
                media_type="application/javascript", headers=NO_STORE)

        @app.get("/styles.css", include_in_schema=False)
        def styles():
            return FileResponse(FRONTEND_DIR / "styles.css", media_type="text/css", headers=NO_STORE)

        @app.get("/manifest.webmanifest", include_in_schema=False)
        def manifest():
            return FileResponse(
                FRONTEND_DIR / "manifest.webmanifest",
                media_type="application/manifest+json", headers=NO_STORE)

        @app.get("/sw.js", include_in_schema=False)
        def service_worker():
            return FileResponse(
                FRONTEND_DIR / "sw.js",
                media_type="application/javascript",
                headers={**NO_STORE, "Service-Worker-Allowed": "/"})

        @app.get("/offline.html", include_in_schema=False)
        def offline():
            return FileResponse(FRONTEND_DIR / "offline.html",
                                headers=NO_STORE)

        @app.get("/app.js", include_in_schema=False)
        def script():
            return FileResponse(
                FRONTEND_DIR / "app.js", media_type="application/javascript",
                headers=NO_STORE,
            )

        @app.get("/openhands.css", include_in_schema=False)
        def openhands_styles():
            return FileResponse(FRONTEND_DIR / "openhands.css",
                                media_type="text/css", headers=NO_STORE)

        @app.get("/openhands.js", include_in_schema=False)
        def openhands_script():
            return FileResponse(FRONTEND_DIR / "openhands.js",
                                media_type="application/javascript",
                                headers=NO_STORE)

        @app.get("/voice-mode.css", include_in_schema=False)
        def voice_mode_styles():
            return FileResponse(FRONTEND_DIR / "voice-mode.css",
                                media_type="text/css", headers=NO_STORE)

        @app.get("/voice-mode.js", include_in_schema=False)
        def voice_mode_script():
            return FileResponse(FRONTEND_DIR / "voice-mode.js",
                                media_type="application/javascript",
                                headers=NO_STORE)

    return app


app = create_app()


if __name__ == "__main__":
    import uvicorn

    cfg = app.state.settings
    uvicorn.run(app, host=cfg.host, port=cfg.port)
