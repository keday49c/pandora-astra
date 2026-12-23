"""MFA do OWNER + verificação de e-mail (rotas novas, integração abaixo).

INTEGRAÇÃO EXATA (frente que edita main/auth/frontend — nada disto foi
editado aqui para não colidir):

1) app/main.py — importar e registrar o router:
       from .routers import (admin, artifacts, auth, billing, builder,
                             conversations, ..., mfa, ...)
       app.include_router(mfa.router)   # junto dos demais include_router

2) app/routers/auth.py — login OWNER (e qualquer conta) com MFA ativo
   exige TOTP/recuperação. Em LoginIn, adicionar o campo opcional:
       class LoginIn(BaseModel):
           email: str = Field(max_length=200)
           password: str = Field(max_length=200)
           mfa_code: str | None = Field(default=None, max_length=32)
   E em login(), DEPOIS de verify_password e do bloqueio, ANTES de
   create_session:
       from ..services import mfa as mfa_service
       try:
           mfa_service.assert_login_mfa(user, payload.mfa_code)
       except mfa_service.MfaRequired as exc:
           raise HTTPException(status_code=401, detail={
               "code": "mfa_required", "message": str(exc)})
       except mfa_service.MfaInvalid as exc:
           raise HTTPException(status_code=401, detail=str(exc))
   (O rate-limit de login existente — 10/15min por IP+e-mail — já cobre
   força bruta no código; o frontend, ao receber code=mfa_required,
   mostra o campo do código e reenvia e-mail+senha+código.)
   PRÉ-REQUISITO no handler global de HTTPException do main.py: hoje ele
   faz str(exc.detail) e descarta exc.headers — o dict acima viraria
   texto e o Retry-After do reenvio de verificação se perderia. Ajuste:
       detail = exc.detail
       content = {"error": {"code": exc.status_code,
                   "message": detail.get("message", "") if isinstance(detail, dict) else str(detail),
                   "request_id": getattr(request.state, "request_id", None)}}
       if isinstance(detail, dict) and detail.get("code"):
           content["error"]["error_code"] = detail["code"]
       return JSONResponse(status_code=exc.status_code, content=content,
                           headers=getattr(exc, "headers", None))
   ATENÇÃO reset de senha: reset_password() hoje cria sessão direto;
   com MFA ativo isso furaria o segundo fator. Trocar o trecho final por:
       if mfa_service.login_requires_mfa(fresh):
           return {"ok": True, "mfa_required": True,
                   "message": "Senha redefinida. Entre com e-mail, senha "
                              "e o código MFA."}
   (sem _set_cookie/create_session nesse caso; sessões antigas já foram
   invalidadas antes, como hoje.)

3) app/routers/auth.py — verificação de e-mail no cadastro (opcional,
   recomendado): em register(), após criar o usuário, em background:
       def _send_verification(settings, user_row):
           from ..services import mfa as mfa_service
           try:
               token = mfa_service.create_email_verification(
                   user_row, enforce_rate_limit=False)
               mfa_service.send_verification_email(settings, user_row, token)
           except Exception:
               pass  # reenvio fica disponível no perfil; nada é fingido
   Login NÃO é bloqueado por e-mail não verificado nesta entrega
   (decisão do David se um dia bloquear; o status já é exposto).

4) Ambiente da VM (fora do repo): PANDORA_MFA_ENCRYPTION_KEY e
   PANDORA_BACKUP_KEY (python -m app.services.backup keygen, uma para
   cada, guardadas fora da VM), PANDORA_BACKUP_DIR apontando para pasta
   fora da VM. Sem a chave de MFA, setup responde 503 honesto.

5) Frontend: tela de segurança do OWNER (setup mostra secret_base32/
   otpauth_uri uma vez, enable pede o código e mostra recovery_codes
   uma vez), campo mfa_code no login quando code=mfa_required, página
   /verificar-email?token=... chamando POST .../email-verification/confirm
   e botão de reenvio usando GET .../mfa/status (email_verified).
"""
from __future__ import annotations

import logging
import time
from collections import defaultdict

from fastapi import APIRouter, BackgroundTasks, HTTPException, Request
from pydantic import BaseModel, Field

from .. import db
from ..deps import current_user, get_settings
from ..services import mfa as mfa_service

router = APIRouter(prefix="/api/v1/auth", tags=["mfa"])
log = logging.getLogger("pandora.mfa")

# Rate-limit das operações MFA sensíveis (memória do processo, como auth.py).
_mfa_hits: dict[str, list[float]] = defaultdict(list)
MFA_WINDOW_SECONDS = 900
MFA_MAX_PER_USER = 20


def _mfa_allowed(user_id: int) -> bool:
    now = time.time()
    key = f"mfa:{user_id}"
    hits = [t for t in _mfa_hits[key] if now - t < MFA_WINDOW_SECONDS]
    if len(_mfa_hits) > 10000:
        _mfa_hits.clear()
    _mfa_hits[key] = hits
    if len(hits) >= MFA_MAX_PER_USER:
        return False
    hits.append(now)
    return True


def _guard(request: Request):
    user = current_user(request)
    if not _mfa_allowed(user["id"]):
        raise HTTPException(status_code=429,
                            detail="Muitas tentativas. Aguarde alguns minutos.")
    return user


def _translate(exc: Exception) -> HTTPException:
    if isinstance(exc, PermissionError):
        return HTTPException(status_code=403, detail=str(exc))
    if isinstance(exc, mfa_service.MfaNotConfigured):
        return HTTPException(
            status_code=503,
            detail="MFA não configurado no servidor (chave de ambiente "
                   "ausente). Nada foi ativado.")
    if isinstance(exc, mfa_service.RateLimited):
        return HTTPException(
            status_code=429, detail=str(exc),
            headers={"Retry-After": str(exc.retry_after_seconds)})
    if isinstance(exc, mfa_service.MfaInvalid):
        return HTTPException(status_code=401, detail=str(exc))
    return HTTPException(status_code=400, detail=str(exc))


class PasswordIn(BaseModel):
    password: str = Field(max_length=200)


class PasswordCodeIn(BaseModel):
    password: str = Field(max_length=200)
    code: str = Field(min_length=4, max_length=32)


@router.get("/mfa/status")
def status(request: Request):
    user = current_user(request)
    result = mfa_service.mfa_status(user["id"])
    fresh = db.query_one("SELECT * FROM users WHERE id = ?", (user["id"],))
    result["email_verified"] = mfa_service.email_verified(fresh)
    result["email_verified_at"] = (
        fresh["email_verified_at"]
        if "email_verified_at" in fresh.keys() else None)
    result["is_owner"] = user["role"] == "OWNER"
    return result


@router.post("/mfa/setup")
def setup(payload: PasswordIn, request: Request):
    """OWNER + senha: gera segredo pendente (mostrado uma única vez)."""
    user = _guard(request)
    try:
        return mfa_service.begin_setup(user, payload.password)
    except (PermissionError, mfa_service.MfaError) as exc:
        raise _translate(exc) from exc


@router.post("/mfa/enable")
def enable(payload: PasswordCodeIn, request: Request):
    """OWNER + senha + TOTP: ativa e devolve códigos de recuperação 1 vez."""
    user = _guard(request)
    try:
        return mfa_service.confirm_enable(user, payload.password, payload.code)
    except (PermissionError, mfa_service.MfaError) as exc:
        raise _translate(exc) from exc


@router.post("/mfa/disable")
def disable(payload: PasswordCodeIn, request: Request):
    user = _guard(request)
    try:
        return mfa_service.disable(user, payload.password, payload.code)
    except (PermissionError, mfa_service.MfaError) as exc:
        raise _translate(exc) from exc


@router.post("/mfa/recovery-codes/regenerate")
def regenerate(payload: PasswordCodeIn, request: Request):
    user = _guard(request)
    try:
        return mfa_service.regenerate_recovery_codes(
            user, payload.password, payload.code)
    except (PermissionError, mfa_service.MfaError) as exc:
        raise _translate(exc) from exc


@router.post("/email-verification/resend")
def resend_verification(request: Request, background: BackgroundTasks):
    """Reenvia o link de verificação (rate-limit no serviço)."""
    user = _guard(request)
    settings = get_settings(request)
    if mfa_service.email_verified(user):
        return {"ok": True, "email_verified": True,
                "message": "Seu e-mail já está verificado."}
    if not settings.azure_email_endpoint or not settings.azure_email_sender:
        raise HTTPException(
            status_code=503,
            detail="Envio de e-mail não configurado no servidor; "
                   "nenhum link foi enviado.")
    try:
        token = mfa_service.create_email_verification(user)
    except mfa_service.MfaError as exc:
        raise _translate(exc) from exc

    def _send() -> None:
        try:
            mfa_service.send_verification_email(settings, user, token)
            log.info("e-mail de verificação enviado (usuário %s)", user["id"])
        except Exception as exc:  # noqa: BLE001 - token nunca vai para log
            log.warning("falha ao enviar verificação: %s", type(exc).__name__)

    background.add_task(_send)
    return {"ok": True, "email_verified": False,
            "message": "Enviamos um link de confirmação para o seu e-mail. "
                       "Ele vale por 24 horas — confira também o spam."}


class EmailVerifyIn(BaseModel):
    token: str = Field(min_length=10, max_length=200)


@router.post("/email-verification/confirm")
def confirm_verification(payload: EmailVerifyIn):
    """Consome o token do link e marca o e-mail como verificado."""
    try:
        mfa_service.verify_email_token(payload.token)
    except mfa_service.MfaError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    return {"ok": True, "email_verified": True,
            "message": "E-mail confirmado. Obrigado!"}
