"""Cadastro, login, logout. Primeiro cadastro = OWNER com workspace próprio."""
from __future__ import annotations

import logging
import re
import time
from collections import defaultdict

from fastapi import APIRouter, BackgroundTasks, HTTPException, Request, Response
from pydantic import BaseModel, Field

from .. import db
from ..deps import current_user, get_settings, public_user, workspace_of
from ..security import (
    SESSION_COOKIE,
    consume_password_reset_token,
    create_password_reset_token,
    create_session,
    delete_session,
    delete_user_sessions,
    hash_password,
    now_iso,
    password_reset_user,
    verify_password,
)

router = APIRouter(prefix="/api/v1/auth", tags=["auth"])
EMAIL_RE = re.compile(r"^[^@\s]+@[^@\s]+\.[^@\s]+$")
log = logging.getLogger("pandora.auth")

# Rate limit da recuperação: por e-mail e por IP (janela de 1h, em memória).
_forgot_hits: dict[str, list[float]] = defaultdict(list)
FORGOT_WINDOW_SECONDS = 3600
FORGOT_MAX_PER_EMAIL = 3
FORGOT_MAX_PER_IP = 10
# Rate limit login/cadastro (janela 15 min, memória do processo).
_auth_hits: dict[str, list[float]] = defaultdict(list)
AUTH_WINDOW_SECONDS = 900
LOGIN_MAX_PER_IP_EMAIL = 10
LOGIN_MAX_PER_IP = 60
REGISTER_MAX_PER_IP = 10
_DUMMY_HASH = None


def _auth_allowed(key: str, limit: int) -> bool:
    now = time.time()
    hits = [t for t in _auth_hits[key] if now - t < AUTH_WINDOW_SECONDS]
    if len(_auth_hits) > 10000:
        _auth_hits.clear()
    _auth_hits[key] = hits
    if len(hits) >= limit:
        return False
    hits.append(now)
    return True


def _client_ip(request: Request) -> str:
    return request.client.host if request.client else "desconhecido"


FORGOT_MESSAGE = (
    "Se existir uma conta com esse e-mail, enviamos um link de redefinição "
    "para ele. O link vale por 60 minutos — confira também o spam."
)


def _forgot_allowed(key: str, limit: int) -> bool:
    now = time.time()
    hits = [t for t in _forgot_hits[key] if now - t < FORGOT_WINDOW_SECONDS]
    _forgot_hits[key] = hits
    if len(hits) >= limit:
        return False
    hits.append(now)
    return True


TERMS_VERSION = "2026-12-23"


class RegisterIn(BaseModel):
    name: str = Field(min_length=1, max_length=120)
    email: str = Field(max_length=200)
    accept_terms: bool = False
    marketing_opt_in: bool = False
    marketing_interest: str = Field(default='geral', max_length=40)
    password: str = Field(min_length=8, max_length=200)


class LoginIn(BaseModel):
    email: str = Field(max_length=200)
    mfa_code: str | None = Field(default=None, max_length=32)
    password: str = Field(max_length=200)


def _set_cookie(response: Response, request: Request, token: str) -> None:
    settings = get_settings(request)
    response.set_cookie(
        SESSION_COOKIE,
        token,
        max_age=settings.session_ttl_hours * 3600,
        httponly=True,
        samesite="lax",
        secure=(settings.cookie_secure or request.url.scheme == "https"
                or request.headers.get("x-forwarded-proto") == "https"),
        path="/",
    )


@router.post("/register", status_code=201)
def register(payload: RegisterIn, request: Request, response: Response,
             background: BackgroundTasks):
    if not _auth_allowed(f"register:{_client_ip(request)}", REGISTER_MAX_PER_IP):
        raise HTTPException(status_code=429, detail="Muitas tentativas. Aguarde alguns minutos.")
    email = payload.email.strip().lower()
    if not EMAIL_RE.match(email):
        raise HTTPException(status_code=422, detail="E-mail inválido.")
    if not payload.accept_terms:
        raise HTTPException(
            status_code=422,
            detail="Para criar a conta, aceite os Termos de Uso e a Política de Privacidade.")
    if db.query_one("SELECT id FROM users WHERE email = ?", (email,)):
        raise HTTPException(status_code=409, detail="Já existe conta com este e-mail.")
    is_first = db.query_one("SELECT COUNT(*) AS c FROM users")["c"] == 0
    role = "OWNER" if is_first else "USER"
    now = now_iso()
    user_id = db.execute(
        "INSERT INTO users (email, name, password_hash, role, plan_id,"
        " terms_accepted_at, terms_version, created_at)"
        " VALUES (?, ?, ?, ?, 'free', ?, ?, ?)",
        (email, payload.name.strip(), hash_password(payload.password), role,
         now, TERMS_VERSION, now),
    )
    if payload.marketing_opt_in:
        interest = payload.marketing_interest if payload.marketing_interest in {
            'geral','jogo3d','programacao','video','automacao','planos'} else 'geral'
        db.execute(
            "INSERT INTO marketing_optins (user_id,email,name,interest,source,consented_at)"
            " VALUES (?,?,?,?, 'cadastro', ?)"
            " ON CONFLICT(email) DO UPDATE SET user_id=excluded.user_id,"
            " name=excluded.name, interest=excluded.interest,"
            " consented_at=excluded.consented_at, unsubscribed_at=NULL, synced_at=NULL",
            (user_id, email, payload.name.strip(), interest, now))
    workspace_id = db.execute(
        "INSERT INTO workspaces (owner_id, name, created_at) VALUES (?, ?, ?)",
        (user_id, f"Workspace de {payload.name.strip()}", now),
    )
    db.execute(
        "INSERT INTO workspace_members (workspace_id, user_id, role) VALUES (?, ?, 'OWNER')",
        (workspace_id, user_id),
    )
    token = create_session(user_id, get_settings(request).session_ttl_hours)
    _set_cookie(response, request, token)
    user = db.query_one("SELECT * FROM users WHERE id = ?", (user_id,))
    from .guest import migrate_guest_conversation
    migrated = migrate_guest_conversation(request, response, user, workspace_id)
    background.add_task(_send_verification, get_settings(request), user)
    return {"user": public_user(user), "workspace_id": workspace_id,
            "guest_conversation_id": migrated}


def _send_verification(settings, user_row) -> None:
    """Verificação de e-mail em background; login nunca é bloqueado por
    e-mail não verificado (status exposto, reenvio no perfil)."""
    from ..services import mfa as mfa_service
    try:
        token = mfa_service.create_email_verification(
            user_row, enforce_rate_limit=False)
        mfa_service.send_verification_email(settings, user_row, token)
    except Exception:  # noqa: BLE001 - nada é fingido; reenvio disponível
        log.warning("verificação de e-mail não enviada (usuário %s)",
                    user_row["id"])


@router.post("/login")
def login(payload: LoginIn, request: Request, response: Response):
    email = payload.email.strip().lower()
    if not (
        _auth_allowed(f"login:{_client_ip(request)}:{email}", LOGIN_MAX_PER_IP_EMAIL)
        and _auth_allowed(f"login-ip:{_client_ip(request)}", LOGIN_MAX_PER_IP)
    ):
        raise HTTPException(status_code=429, detail="Muitas tentativas. Aguarde alguns minutos.")
    user = db.query_one("SELECT * FROM users WHERE email = ?", (email,))
    if user is None:
        global _DUMMY_HASH
        if _DUMMY_HASH is None:
            _DUMMY_HASH = hash_password("pandora-dummy-timing-equalizer")
        verify_password(payload.password, _DUMMY_HASH)
        raise HTTPException(status_code=401, detail="E-mail ou senha incorretos.")
    if not verify_password(payload.password, user["password_hash"]):
        raise HTTPException(status_code=401, detail="E-mail ou senha incorretos.")
    if user["blocked"] and user["role"] != "OWNER":
        raise HTTPException(
            status_code=403,
            detail="Conta bloqueada. Fale com o suporte: usaesuporte@gmail.com.")
    # MFA só exige código de quem ativou (nunca trava quem não ativou).
    from ..services import mfa as mfa_service
    try:
        mfa_service.assert_login_mfa(user, payload.mfa_code)
    except mfa_service.MfaRequired as exc:
        raise HTTPException(status_code=401, detail={
            "code": "mfa_required", "message": str(exc)}) from exc
    except mfa_service.MfaInvalid as exc:
        raise HTTPException(status_code=401, detail=str(exc)) from exc
    token = create_session(user["id"], get_settings(request).session_ttl_hours)
    _set_cookie(response, request, token)
    from .guest import migrate_guest_conversation
    migrated = migrate_guest_conversation(
        request, response, user, workspace_of(user))
    return {"user": public_user(user), "workspace_id": workspace_of(user),
            "guest_conversation_id": migrated}


class ForgotPasswordIn(BaseModel):
    email: str = Field(max_length=200)


def _send_reset_email(settings, user) -> None:
    """Roda em background; token/link nunca vão para log."""
    from ..services.email import send_password_reset_email

    token = create_password_reset_token(user["id"])
    reset_url = f"{settings.public_base_url}/redefinir-senha?token={token}"
    try:
        send_password_reset_email(settings, user["email"], user["name"], reset_url)
        log.info("e-mail de redefinição enviado (usuário %s)", user["id"])
    except Exception as exc:  # noqa: BLE001 - resposta já foi genérica
        log.warning("falha ao enviar e-mail de redefinição: %s", type(exc).__name__)


@router.post("/forgot-password")
def forgot_password(payload: ForgotPasswordIn, request: Request,
                    background: BackgroundTasks):
    """Solicita link de redefinição por e-mail.

    Anti-enumeração: a resposta é sempre a mesma, exista ou não a conta.
    Rate limit por e-mail e por IP; acima do limite, nada é enviado e a
    resposta continua igual.
    """
    email = payload.email.strip().lower()
    ip = request.client.host if request.client else "desconhecido"
    allowed = _forgot_allowed(f"email:{email}", FORGOT_MAX_PER_EMAIL)
    allowed = _forgot_allowed(f"ip:{ip}", FORGOT_MAX_PER_IP) and allowed
    if allowed and EMAIL_RE.match(email):
        user = db.query_one("SELECT * FROM users WHERE email = ?", (email,))
        if user is not None:
            background.add_task(_send_reset_email, get_settings(request), user)
    return {"ok": True, "message": FORGOT_MESSAGE}


class ResetCheckIn(BaseModel):
    token: str = Field(min_length=10, max_length=200)


class ResetPasswordIn(BaseModel):
    token: str = Field(min_length=10, max_length=200)
    password: str = Field(min_length=8, max_length=200)


@router.post("/reset-password/check")
def reset_password_check(payload: ResetCheckIn):
    """Valida o link sem consumi-lo (a tela chama antes de mostrar o formulário)."""
    if password_reset_user(payload.token) is None:
        raise HTTPException(
            status_code=400,
            detail="Link de redefinição inválido, expirado ou já utilizado. Peça um novo link.",
        )
    return {"valid": True}


@router.post("/reset-password")
def reset_password(payload: ResetPasswordIn, request: Request, response: Response):
    """Define nova senha com token de uso único, invalida sessões antigas e entra direto."""
    user = password_reset_user(payload.token)
    if user is None:
        raise HTTPException(
            status_code=400,
            detail="Link de redefinição inválido, expirado ou já utilizado. Peça um novo link.",
        )
    db.execute(
        "UPDATE users SET password_hash = ? WHERE id = ?",
        (hash_password(payload.password), user["id"]),
    )
    consume_password_reset_token(payload.token)
    delete_user_sessions(user["id"])
    # Com MFA ativo, reset NÃO cria sessão (não fura o segundo fator).
    from ..services import mfa as mfa_service
    fresh = db.query_one("SELECT * FROM users WHERE id = ?", (user["id"],))
    if mfa_service.login_requires_mfa(fresh):
        return {"ok": True, "mfa_required": True,
                "message": "Senha redefinida. Entre com e-mail, senha "
                           "e o código MFA."}
    settings = get_settings(request)
    token = create_session(user["id"], settings.session_ttl_hours)
    _set_cookie(response, request, token)
    fresh = db.query_one("SELECT * FROM users WHERE id = ?", (user["id"],))
    return {"user": public_user(fresh), "workspace_id": workspace_of(fresh)}


@router.post("/logout")
def logout(request: Request, response: Response):
    delete_session(request.cookies.get(SESSION_COOKIE))
    response.delete_cookie(SESSION_COOKIE, path="/")
    return {"ok": True}


@router.get("/me")
def me(request: Request):
    user = current_user(request)
    workspace = db.query_one(
        "SELECT * FROM workspaces WHERE id = ?", (workspace_of(user),)
    )
    return {
        "user": public_user(user),
        "workspace": {"id": workspace["id"], "name": workspace["name"]},
    }
