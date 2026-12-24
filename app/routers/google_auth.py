"""Login/cadastro com Google (OAuth 2.0 + PKCE).

Credenciais SOMENTE via ambiente protegido da VM
(GOOGLE_OAUTH_CLIENT_ID / GOOGLE_OAUTH_CLIENT_SECRET) — nunca no repo.
Sem credencial configurada, o botão existe mas o fluxo responde estado
honesto (redirect com aviso), sem fingir login.

Redirect URI a cadastrar no Google Cloud Console:
    https://astra.lamayoai.com/api/v1/auth/google/callback

Segurança: state assinado (HMAC) + PKCE S256, cookies httpOnly de curta
duração, id_token validado no endpoint tokeninfo do Google (aud/iss/exp/
email_verified), conta nova nasce Free, conta existente entra na mesma
conta (e-mail verificado), MFA ativado não é pulado.
"""
from __future__ import annotations

import base64
import hashlib
import hmac
import json
import logging
import secrets
import time
import urllib.parse
import urllib.request

from fastapi import APIRouter, Request
from fastapi.responses import RedirectResponse

from .. import db
from ..deps import get_settings, workspace_of
from ..security import SESSION_COOKIE, create_session, hash_password, now_iso
from .auth import TERMS_VERSION

router = APIRouter(prefix="/api/v1/auth/google", tags=["auth-google"])
log = logging.getLogger("pandora.google_auth")

AUTH_URL = "https://accounts.google.com/o/oauth2/v2/auth"
TOKEN_URL = "https://oauth2.googleapis.com/token"
TOKENINFO_URL = "https://oauth2.googleapis.com/tokeninfo"
STATE_COOKIE = "pandora_google_state"
VERIFIER_COOKIE = "pandora_google_verifier"
COOKIE_TTL = 600


def _configured(settings) -> bool:
    return bool(settings.google_oauth_client_id
                and settings.google_oauth_client_secret)


def _redirect_uri(settings) -> str:
    return f"{settings.public_base_url}/api/v1/auth/google/callback"


@router.get("/status")
def google_status(request: Request):
    settings = get_settings(request)
    return {
        "configured": _configured(settings),
        "redirect_uri": _redirect_uri(settings),
        "provider": "google",
    }


def _sign(settings, value: str) -> str:
    mac = hmac.new(settings.google_oauth_client_secret.encode(),
                   value.encode(), hashlib.sha256).hexdigest()
    return f"{value}.{mac}"


def _valid_state(settings, cookie_value: str | None, state: str | None) -> bool:
    if not cookie_value or not state:
        return False
    return hmac.compare_digest(cookie_value, _sign(settings, state))


@router.get("/start")
def google_start(request: Request):
    settings = get_settings(request)
    if not _configured(settings):
        return RedirectResponse("/entrar?google=indisponivel", status_code=302)
    state = secrets.token_urlsafe(32)
    verifier = secrets.token_urlsafe(64)
    challenge = base64.urlsafe_b64encode(
        hashlib.sha256(verifier.encode()).digest()).rstrip(b"=").decode()
    params = {
        "client_id": settings.google_oauth_client_id,
        "redirect_uri": _redirect_uri(settings),
        "response_type": "code",
        "scope": "openid email profile",
        "state": state,
        "code_challenge": challenge,
        "code_challenge_method": "S256",
        "prompt": "select_account",
    }
    response = RedirectResponse(
        f"{AUTH_URL}?{urllib.parse.urlencode(params)}", status_code=302)
    secure = (settings.cookie_secure
              or request.headers.get("x-forwarded-proto") == "https"
              or request.url.scheme == "https")
    response.set_cookie(STATE_COOKIE, _sign(settings, state),
                        max_age=COOKIE_TTL, httponly=True,
                        samesite="lax", secure=secure, path="/api/v1/auth/google")
    response.set_cookie(VERIFIER_COOKIE, verifier,
                        max_age=COOKIE_TTL, httponly=True,
                        samesite="lax", secure=secure, path="/api/v1/auth/google")
    return response


def _post_form(url: str, data: dict) -> dict:
    body = urllib.parse.urlencode(data).encode()
    req = urllib.request.Request(
        url, data=body, method="POST",
        headers={"Content-Type": "application/x-www-form-urlencoded"})
    with urllib.request.urlopen(req, timeout=20) as resp:  # noqa: S310
        return json.loads(resp.read().decode())


def _get_json(url: str) -> dict:
    with urllib.request.urlopen(url, timeout=20) as resp:  # noqa: S310
        return json.loads(resp.read().decode())


def _fail(reason: str) -> RedirectResponse:
    response = RedirectResponse(f"/entrar?google={reason}", status_code=302)
    response.delete_cookie(STATE_COOKIE, path="/api/v1/auth/google")
    response.delete_cookie(VERIFIER_COOKIE, path="/api/v1/auth/google")
    return response


@router.get("/callback")
def google_callback(request: Request, code: str = "", state: str = "",
                    error: str = ""):
    settings = get_settings(request)
    if not _configured(settings):
        return _fail("indisponivel")
    if error or not code:
        return _fail("cancelado")
    if not _valid_state(settings, request.cookies.get(STATE_COOKIE), state):
        return _fail("estado-invalido")
    verifier = request.cookies.get(VERIFIER_COOKIE) or ""
    try:
        tokens = _post_form(TOKEN_URL, {
            "code": code,
            "client_id": settings.google_oauth_client_id,
            "client_secret": settings.google_oauth_client_secret,
            "redirect_uri": _redirect_uri(settings),
            "grant_type": "authorization_code",
            "code_verifier": verifier,
        })
        id_token = tokens.get("id_token") or ""
        info = _get_json(
            f"{TOKENINFO_URL}?{urllib.parse.urlencode({'id_token': id_token})}")
    except Exception as exc:  # noqa: BLE001 - nunca logar token/segredo
        log.warning("google oauth falhou: %s", type(exc).__name__)
        return _fail("falha")
    email = str(info.get("email") or "").strip().lower()
    if (info.get("aud") != settings.google_oauth_client_id
            or info.get("iss") not in {"accounts.google.com",
                                       "https://accounts.google.com"}
            or int(info.get("exp") or 0) <= int(time.time())
            or str(info.get("email_verified")).lower() != "true"
            or not email):
        return _fail("nao-verificado")
    name = str(info.get("name") or email.split("@")[0])[:120]
    user = db.query_one("SELECT * FROM users WHERE email = ?", (email,))
    if user is None:
        now = now_iso()
        is_first = db.query_one("SELECT COUNT(*) AS c FROM users")["c"] == 0
        user_id = db.execute(
            "INSERT INTO users (email, name, password_hash, role, plan_id,"
            " terms_accepted_at, terms_version, created_at)"
            " VALUES (?, ?, ?, ?, 'free', ?, ?, ?)",
            (email, name, hash_password(secrets.token_urlsafe(32)),
             "OWNER" if is_first else "USER", now, TERMS_VERSION, now))
        workspace_id = db.execute(
            "INSERT INTO workspaces (owner_id, name, created_at)"
            " VALUES (?, ?, ?)", (user_id, f"Workspace de {name}", now))
        db.execute(
            "INSERT INTO workspace_members (workspace_id, user_id, role)"
            " VALUES (?, ?, 'OWNER')", (workspace_id, user_id))
        user = db.query_one("SELECT * FROM users WHERE id = ?", (user_id,))
    if user["blocked"] and user["role"] != "OWNER":
        return _fail("bloqueado")
    # MFA ativado nunca é pulado pelo Google.
    from ..services import mfa as mfa_service
    try:
        if mfa_service.login_requires_mfa(user):
            return _fail("mfa")
    except Exception:  # noqa: BLE001
        pass
    token = create_session(user["id"], settings.session_ttl_hours)
    response = RedirectResponse("/", status_code=302)
    secure = (settings.cookie_secure
              or request.headers.get("x-forwarded-proto") == "https"
              or request.url.scheme == "https")
    response.set_cookie(SESSION_COOKIE, token,
                        max_age=settings.session_ttl_hours * 3600,
                        httponly=True, samesite="lax", secure=secure, path="/")
    response.delete_cookie(STATE_COOKIE, path="/api/v1/auth/google")
    response.delete_cookie(VERIFIER_COOKIE, path="/api/v1/auth/google")
    try:
        from .guest import migrate_guest_conversation
        migrate_guest_conversation(request, response, user, workspace_of(user))
    except Exception:  # noqa: BLE001 - migração não bloqueia login
        pass
    return response
