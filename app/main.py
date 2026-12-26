"""Pandora Astra v0.6 — backend FastAPI + SPA estática servida pelo backend."""
from __future__ import annotations

import asyncio
import contextlib
import html as _html
import re
import shutil
import uuid
from pathlib import Path

from fastapi import FastAPI, HTTPException, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import FileResponse, HTMLResponse, JSONResponse, PlainTextResponse, Response
from fastapi.staticfiles import StaticFiles
from starlette.exceptions import HTTPException as StarletteHTTPException

from . import db
from .config import Settings, load_settings
from .routers import (admin, artifacts, auth, billing, builder, conversations, google_auth,
                      design, downloads, executable, extensions, flow, guest, images, local_ai,
                      gameverse, media, memories, mfa, misc, music, notifications, office,
                      openhands, profile, projects, quality, research,
                      sandbox, studio3d, visits, workspaces)
from .security import SESSION_COOKIE, user_for_token
from .services import ai as ai_service
from .services import alerts as alerts_service
from .services import automations as automations_service
from .services import executable as executable_service
from .services import i18n
from .services import image_gen as image_gen_service
from .services import visits as visits_service
from .services.observability import ObservabilityMiddleware

def _request_lang(request: Request) -> str:
    """Idioma do erro: ?lang= > /en > Accept-Language > usuário salvo."""
    user = None
    with contextlib.suppress(Exception):
        user = user_for_token(request.cookies.get(SESSION_COOKIE))
    return i18n.request_lang(request, user)


BASE_DIR = Path(__file__).resolve().parent.parent
FRONTEND_DIR = BASE_DIR / "frontend"
VERSION = "0.9.0"


try:  # Mitigação Pillow CVE sem correção publicada: teto de pixels.
    from PIL import Image as _PILImage
    _PILImage.MAX_IMAGE_PIXELS = 40_000_000
except Exception:
    pass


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
                       music.resume_pending_music_jobs,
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
        # CSRF, duas barreiras em toda mutação /api (exceto webhook
        # com assinatura e auth por token/bearer, que não é ambiente):
        # 1) Origin/Sec-Fetch cross-site = 403 SEMPRE, inclusive nas
        #    rotas públicas pré-login (login/register/reset/suporte/
        #    beacon): fecha login-CSRF e guest-chat forjado de outro
        #    site sem quebrar cliente não-navegador (sem Origin).
        # 2) Mutação com cookie de sessão/visitante fora das rotas
        #    públicas exige X-Requested-With (impossível em form/fetch
        #    cross-site sem preflight CORS, que não concedemos).
        #    Sem header = 403, mesmo sem Origin.
        _csrf_public = (
            path in {"/api/v1/auth/register", "/api/v1/auth/login",
                     "/api/v1/auth/forgot-password",
                     "/api/v1/auth/reset-password",
                     "/api/v1/auth/reset-password/check",
                     "/api/v1/admin/support/messages",
                     "/api/v1/visits/beacon",
                     "/api/v1/profile/email-change/confirm",
                     "/api/v1/auth/email-verification/confirm"}
        )
        _mutating = (
            request.method in {"POST", "PUT", "PATCH", "DELETE"}
            and path.startswith("/api/")
            and not path.startswith("/api/v1/webhooks/")
            and not request.headers.get("x-billing-token")
            and not request.headers.get("x-reconcile-token")
            and not request.headers.get("authorization")
        )
        if _mutating:
            def _authority(value: str) -> str:
                host = value.split("://", 1)[-1].split("/", 1)[0].lower()
                for suffix in (":80", ":443"):
                    if host.endswith(suffix):
                        host = host[: -len(suffix)]
                return host

            origin = request.headers.get("origin", "")
            cross_site = (
                request.headers.get("sec-fetch-site") == "cross-site"
                or (bool(origin) and _authority(origin)
                    != _authority(request.headers.get("host", "")))
            )
            needs_header = (
                not _csrf_public
                and (request.cookies.get(SESSION_COOKIE)
                     or request.cookies.get(guest.GUEST_COOKIE))
            )
            if cross_site or (
                needs_header
                and not request.headers.get("x-requested-with")
            ):
                lang = _request_lang(request)
                response = JSONResponse(status_code=403, content={"error": {
                    "code": 403, "message": i18n.t(lang, "csrf_blocked"),
                    "lang": lang,
                    "request_id": request.state.request_id}})
                response.headers["Content-Language"] = i18n.HTML_LANG[lang]
                response.headers["X-Request-Id"] = request.state.request_id
                return response
        response = await call_next(request)
        # Contador de visitas (padrão Gaia): carga de página HTML conta
        # no servidor como desconhecido/bot; o beacon do navegador
        # confirma humano depois, sem contar duas vezes.
        if (request.method == "GET" and response.status_code == 200
                and path in visits_service.PAGE_PATHS):
            with contextlib.suppress(Exception):
                visits_service.record_page_view(request, path)
        response.headers["X-Request-Id"] = request.state.request_id
        if "content-language" not in response.headers:
            lang = i18n.request_lang(request)
            response.headers["Content-Language"] = i18n.HTML_LANG[lang]
        vary = response.headers.get("Vary", "")
        if "Accept-Language" not in vary:
            response.headers["Vary"] = (
                f"{vary}, Accept-Language" if vary else "Accept-Language")
        response.headers.setdefault("X-Content-Type-Options", "nosniff")
        response.headers.setdefault("X-Frame-Options", "DENY")
        response.headers.setdefault("Referrer-Policy", "same-origin")
        response.headers.setdefault(
            "Permissions-Policy", "camera=(self), microphone=(self), geolocation=()")
        if path.startswith("/assets/vendor/"):
            # Vendor público (Three.js): módulo importado pelo preview em
            # origem opaca (Origin: null) exige CORS, senão o jogo 3D
            # gerado não abre mesmo com o arquivo servido.
            response.headers.setdefault("Access-Control-Allow-Origin", "*")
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
                "manifest-src 'self'; object-src 'none'; frame-ancestors 'none'; "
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
                        "/styles.css", "/app.js", "/i18n.js", "/legal-en.js",
                        "/openhands.css", "/openhands.js",
                        "/voice-mode.css", "/voice-mode.js",
                        "/baixar", "/baixar.js", "/gameverse", "/gameverse.css", "/gameverse.js",
                        "/manifest.webmanifest",
                        "/sw.js", "/offline.html", "/offline.js"}
            or path.startswith("/assets/")
            or path.startswith("/api/v1/downloads")
            or path == "/en" or path.startswith("/en/")
            or path in {"/robots.txt", "/sitemap.xml"}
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
                    lang = _request_lang(request)
                    custom = data.get("message") or ""
                    message = (
                        i18n.translate_message(custom, lang) if custom
                        else i18n.t(lang, "maintenance"))
                    return JSONResponse(status_code=503, content={"error": {
                        "code": 503,
                        "message": message,
                        "lang": lang,
                        "maintenance": True,
                        "support_email": "usaesuporte@gmail.com",
                    }}, headers={"Content-Language": i18n.HTML_LANG[lang]})
        return await call_next(request)

    @app.exception_handler(HTTPException)
    @app.exception_handler(StarletteHTTPException)
    async def http_error(request: Request, exc: HTTPException):
        # Erros principais no idioma do usuário (?lang= > /en > idioma
        # salvo > Accept-Language > PT): tradução central das
        # mensagens conhecidas, sem reescrever cada router.
        lang = _request_lang(request)
        detail = exc.detail
        message = (detail.get("message", "")
                   if isinstance(detail, dict) else str(detail))
        if exc.status_code == 404 and message == "Not Found":
            message = i18n.t(lang, "not_found")
        else:
            message = i18n.translate_message(message, lang)
        content = {"error": {
            "code": exc.status_code,
            "message": message,
            "lang": lang,
            "request_id": getattr(request.state, "request_id", None)}}
        if isinstance(detail, dict) and detail.get("code"):
            content["error"]["error_code"] = detail["code"]
        headers = dict(getattr(exc, "headers", None) or {})
        headers.setdefault("Content-Language", i18n.HTML_LANG[lang])
        return JSONResponse(status_code=exc.status_code, content=content,
                            headers=headers)

    @app.exception_handler(RequestValidationError)
    async def validation_error(request: Request, exc: RequestValidationError):
        lang = _request_lang(request)
        return JSONResponse(
            status_code=422,
            headers={"Content-Language": i18n.HTML_LANG[lang]},
            content={
                "error": {
                    "code": 422,
                    "message": i18n.t(lang, "validation_error"),
                    "lang": lang,
                    "details": [
                        {"field": ".".join(str(p) for p in e["loc"]),
                         "message": e["msg"]}
                        for e in exc.errors()
                    ],
                    "request_id": getattr(request.state, "request_id", None),
                }
            },
        )

    @app.api_route("/health/live", methods=["GET", "HEAD"], tags=["health"])
    def health_live():
        return {"status": "ok", "service": "pandora-astra", "version": VERSION}

    @app.api_route("/health/ready", methods=["GET", "HEAD"], tags=["health"])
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
    app.include_router(gameverse.router)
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
    app.include_router(visits.router)

    if FRONTEND_DIR.is_dir():
        app.mount(
            "/assets",
            StaticFiles(directory=str(FRONTEND_DIR / "assets")),
            name="assets",
        )

        NO_STORE = {"Cache-Control": "no-store"}

        # SEO bilíngue: mesma SPA servida em PT (/, /planos, ...) e EN
        # (/en, /en/planos, ... ou ?lang=en), com <html lang>, title,
        # description, canonical, hreflang (pt-BR/en/x-default) e
        # Open Graph no idioma da rota. O texto da SPA é do frontend;
        # o backend entrega a rota e os metadados certos.
        _SEO_TEXT = {
            "pt": {
                "title": "Pandora Astra",
                "description": ("Pandora Astra — crie projetos, documentos, "
                                "sites, jogos e automações com IA."),
            },
            "en": {
                "title": ("Pandora Astra — Create projects, documents, "
                          "websites, games and automations with AI"),
                "description": ("Pandora Astra — create projects, "
                                "documents, websites, games and "
                                "automations with AI. Plans in USD, "
                                "paid securely with Stripe."),
            },
        }
        _SPA_PATHS = ("/", "/entrar", "/login", "/cadastro",
                      "/recuperar-senha", "/redefinir-senha", "/planos",
                      "/termos", "/privacidade", "/admin", "/perfil", "/ferramentas",
                      "/confirmar-email", "/verificar-email")

        def _seo_urls(pt_path: str) -> tuple[str, str]:
            base = settings.public_base_url.rstrip("/")
            pt_url = base + pt_path
            en_url = base + ("/en" if pt_path == "/" else f"/en{pt_path}")
            return pt_url, en_url

        def _seo_head(pt_path: str, lang: str, title: str,
                      description: str) -> str:
            pt_url, en_url = _seo_urls(pt_path)
            canonical = en_url if lang == "en" else pt_url
            verification = ""
            token = getattr(settings, "google_site_verification", "").strip()
            if token:
                verification = (
                    '<meta name="google-site-verification" '
                    f'content="{_html.escape(token, quote=True)}">\n')
            return (
                verification
                + '<meta name="robots" content="index,follow,'
                  'max-image-preview:large">\n'
                + f'<link rel="canonical" href="{canonical}">\n'
                + f'<link rel="alternate" hreflang="pt-BR" href="{pt_url}">\n'
                + f'<link rel="alternate" hreflang="en" href="{en_url}">\n'
                + f'<link rel="alternate" hreflang="x-default" href="{pt_url}">\n'
                + '<meta property="og:type" content="website">\n'
                + '<meta property="og:site_name" content="Pandora Astra">\n'
                + f'<meta property="og:title" content="{_html.escape(title, quote=True)}">\n'
                + f'<meta property="og:description" content="{_html.escape(description, quote=True)}">\n'
                + f'<meta property="og:url" content="{canonical}">\n'
                + f'<meta property="og:locale" content="{i18n.OG_LOCALE[lang]}">\n'
                + f'<meta property="og:locale:alternate" content="{i18n.OG_LOCALE["pt" if lang == "en" else "en"]}">\n'
                + '<meta name="twitter:card" content="summary">\n'
            )

        def _render_static_seo(request: Request, pt_path: str,
                               filename: str, texts: dict) -> HTMLResponse:
            lang = i18n.request_lang(request)
            title, description = texts[lang]
            page = (FRONTEND_DIR / filename).read_text(encoding="utf-8")
            page = re.sub(r'<html lang="[^"]*"',
                          f'<html lang="{i18n.HTML_LANG[lang]}"', page, count=1)
            page = re.sub(
                r'<meta name="description" content="[^"]*">',
                f'<meta name="description" content="{_html.escape(description, quote=True)}">',
                page, count=1)
            page = re.sub(r"<title>[^<]*</title>",
                          f"<title>{_html.escape(title)}</title>",
                          page, count=1)
            page = re.sub(r'<link rel="(?:canonical|alternate)"[^>]*>\n?', "", page)
            page = re.sub(
                r'<meta (?:property="og:[^"]*"|name="(?:twitter:[^"]*|robots|google-site-verification)")[^>]*>\n?',
                "", page)
            page = page.replace(
                "</head>",
                _seo_head(pt_path, lang, title, description) + "</head>", 1)
            return HTMLResponse(page, headers={
                **NO_STORE,
                "Content-Language": i18n.HTML_LANG[lang],
                "Vary": "Accept-Language",
            })

        def _render_index(request: Request, pt_path: str) -> HTMLResponse:
            lang = i18n.request_lang(request)
            pt_url, en_url = _seo_urls(pt_path)
            canonical = en_url if lang == "en" else pt_url
            text = _SEO_TEXT[lang]
            page = (FRONTEND_DIR / "index.html").read_text(encoding="utf-8")
            page = re.sub(r'<html lang="[^"]*"',
                          f'<html lang="{i18n.HTML_LANG[lang]}"', page, count=1)
            page = re.sub(
                r'<meta name="description" content="[^"]*">',
                f'<meta name="description" content="{_html.escape(text["description"], quote=True)}">',
                page, count=1)
            page = re.sub(r"<title>[^<]*</title>",
                          f"<title>{_html.escape(text['title'])}</title>",
                          page, count=1)
            # Remove SEO estático do arquivo e injeta o desta rota.
            page = re.sub(r'<link rel="(?:canonical|alternate)"[^>]*>\n?', "", page)
            page = re.sub(r'<meta (?:property="og:[^"]*"|name="twitter:[^"]*")[^>]*>\n?', "", page)
            seo = _seo_head(pt_path, lang, text["title"], text["description"])
            page = page.replace("</head>", seo + "</head>", 1)
            return HTMLResponse(page, headers={
                **NO_STORE,
                "Content-Language": i18n.HTML_LANG[lang],
                "Vary": "Accept-Language",
            })

        def _make_index(pt_path: str):
            def _index(request: Request):
                return _render_index(request, pt_path)
            return _index

        for _pt_path in _SPA_PATHS:
            app.api_route(_pt_path, methods=["GET", "HEAD"], include_in_schema=False)(_make_index(_pt_path))
            _en_path = "/en" if _pt_path == "/" else f"/en{_pt_path}"
            app.api_route(_en_path, methods=["GET", "HEAD"], include_in_schema=False)(_make_index(_pt_path))

        @app.api_route("/robots.txt", methods=["GET", "HEAD"], include_in_schema=False)
        def robots():
            base = settings.public_base_url.rstrip("/")
            return PlainTextResponse(
                "User-agent: *\nAllow: /\nDisallow: /api/\n"
                "Disallow: /admin\nDisallow: /en/admin\n"
                "Disallow: /perfil\nDisallow: /en/perfil\n"
                f"Sitemap: {base}/sitemap.xml\n",
                headers=NO_STORE)

        @app.api_route("/sitemap.xml", methods=["GET", "HEAD"], include_in_schema=False)
        def sitemap():
            entries = []
            for pt_path in ("/", "/planos", "/gameverse", "/baixar",
                            "/cadastro", "/entrar", "/termos",
                            "/privacidade"):
                pt_url, en_url = _seo_urls(pt_path)
                entries.append(
                    "  <url>\n"
                    f"    <loc>{_html.escape(pt_url)}</loc>\n"
                    f'    <xhtml:link rel="alternate" hreflang="pt-BR" href="{_html.escape(pt_url, quote=True)}"/>\n'
                    f'    <xhtml:link rel="alternate" hreflang="en" href="{_html.escape(en_url, quote=True)}"/>\n'
                    f'    <xhtml:link rel="alternate" hreflang="x-default" href="{_html.escape(pt_url, quote=True)}"/>\n'
                    "  </url>")
                entries.append(
                    "  <url>\n"
                    f"    <loc>{_html.escape(en_url)}</loc>\n"
                    f'    <xhtml:link rel="alternate" hreflang="pt-BR" href="{_html.escape(pt_url, quote=True)}"/>\n'
                    f'    <xhtml:link rel="alternate" hreflang="en" href="{_html.escape(en_url, quote=True)}"/>\n'
                    f'    <xhtml:link rel="alternate" hreflang="x-default" href="{_html.escape(pt_url, quote=True)}"/>\n'
                    "  </url>")
            body = (
                '<?xml version="1.0" encoding="UTF-8"?>\n'
                '<urlset xmlns="http://www.sitemaps.org/schemas/sitemap/0.9" '
                'xmlns:xhtml="http://www.w3.org/1999/xhtml">\n'
                + "\n".join(entries) + "\n</urlset>\n")
            return Response(body, media_type="application/xml",
                            headers=NO_STORE)

        @app.api_route("/favicon.ico", methods=["GET", "HEAD"], include_in_schema=False)
        def favicon_ico():
            return FileResponse(FRONTEND_DIR / "assets" / "favicon.svg",
                                media_type="image/svg+xml", headers=NO_STORE)

        @app.api_route("/baixar", methods=["GET", "HEAD"], include_in_schema=False)
        @app.api_route("/en/baixar", methods=["GET", "HEAD"], include_in_schema=False)
        def baixar(request: Request):
            return _render_static_seo(request, "/baixar", "baixar.html", {
                "pt": ("Baixar para Windows — Pandora Astra",
                       "Baixe o Pandora Astra para Windows: instalador oficial com tamanho e SHA-256 para conferência."),
                "en": ("Download for Windows — Pandora Astra",
                       "Download Pandora Astra for Windows: official installer with size and SHA-256 checksum."),
            })

        @app.api_route("/gameverse", methods=["GET", "HEAD"], include_in_schema=False)
        @app.api_route("/en/gameverse", methods=["GET", "HEAD"], include_in_schema=False)
        def gameverse_page(request: Request):
            return _render_static_seo(request, "/gameverse", "gameverse.html", {
                "pt": ("Astra GameVerse — Pandora Astra",
                       "Astra GameVerse — gameplay ao vivo comentada por IA, Breaking News, Wanted AI e Gamer DNA. Universo gamer original e fictício da Pandora Astra."),
                "en": ("Astra GameVerse — Pandora Astra",
                       "Astra GameVerse — AI-commented live gameplay, Breaking News, Wanted AI and Gamer DNA. An original fictional gaming universe by Pandora Astra."),
            })

        @app.api_route("/gameverse.css", methods=["GET", "HEAD"], include_in_schema=False)
        def gameverse_css():
            return FileResponse(FRONTEND_DIR / "gameverse.css",
                                media_type="text/css", headers=NO_STORE)

        @app.api_route("/gameverse.js", methods=["GET", "HEAD"], include_in_schema=False)
        def gameverse_js():
            return FileResponse(FRONTEND_DIR / "gameverse.js",
                                media_type="application/javascript", headers=NO_STORE)

        @app.api_route("/baixar.js", methods=["GET", "HEAD"], include_in_schema=False)
        def baixar_js():
            return FileResponse(
                FRONTEND_DIR / "baixar.js",
                media_type="application/javascript", headers=NO_STORE)

        @app.api_route("/styles.css", methods=["GET", "HEAD"], include_in_schema=False)
        def styles():
            return FileResponse(FRONTEND_DIR / "styles.css", media_type="text/css", headers=NO_STORE)

        @app.api_route("/manifest.webmanifest", methods=["GET", "HEAD"], include_in_schema=False)
        def manifest():
            return FileResponse(
                FRONTEND_DIR / "manifest.webmanifest",
                media_type="application/manifest+json", headers=NO_STORE)

        @app.api_route("/sw.js", methods=["GET", "HEAD"], include_in_schema=False)
        def service_worker():
            return FileResponse(
                FRONTEND_DIR / "sw.js",
                media_type="application/javascript",
                headers={**NO_STORE, "Service-Worker-Allowed": "/"})

        @app.api_route("/offline.html", methods=["GET", "HEAD"], include_in_schema=False)
        def offline():
            return FileResponse(FRONTEND_DIR / "offline.html",
                                headers=NO_STORE)

        @app.api_route("/offline.js", methods=["GET", "HEAD"], include_in_schema=False)
        def offline_js():
            return FileResponse(
                FRONTEND_DIR / "offline.js",
                media_type="application/javascript", headers=NO_STORE)

        @app.api_route("/app.js", methods=["GET", "HEAD"], include_in_schema=False)
        def script():
            return FileResponse(
                FRONTEND_DIR / "app.js", media_type="application/javascript",
                headers=NO_STORE,
            )

        @app.api_route("/i18n.js", methods=["GET", "HEAD"], include_in_schema=False)
        def i18n_script():
            return FileResponse(
                FRONTEND_DIR / "i18n.js",
                media_type="application/javascript", headers=NO_STORE)

        @app.api_route("/legal-en.js", methods=["GET", "HEAD"], include_in_schema=False)
        def legal_en_script():
            return FileResponse(
                FRONTEND_DIR / "legal-en.js",
                media_type="application/javascript", headers=NO_STORE)

        @app.api_route("/openhands.css", methods=["GET", "HEAD"], include_in_schema=False)
        def openhands_styles():
            return FileResponse(FRONTEND_DIR / "openhands.css",
                                media_type="text/css", headers=NO_STORE)

        @app.api_route("/openhands.js", methods=["GET", "HEAD"], include_in_schema=False)
        def openhands_script():
            return FileResponse(FRONTEND_DIR / "openhands.js",
                                media_type="application/javascript",
                                headers=NO_STORE)

        @app.api_route("/voice-mode.css", methods=["GET", "HEAD"], include_in_schema=False)
        def voice_mode_styles():
            return FileResponse(FRONTEND_DIR / "voice-mode.css",
                                media_type="text/css", headers=NO_STORE)

        @app.api_route("/voice-mode.js", methods=["GET", "HEAD"], include_in_schema=False)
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
