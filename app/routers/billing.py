"""Rotas de billing Pandora Astra: planos, checkout, webhooks, reconciliação.

Webhook é dica: registra idempotente, verifica assinatura quando o segredo
está configurado e só aplica entitlement após confirmação por API do
provedor ou reconciliação externa verificada (token interno/OWNER).
"""
from __future__ import annotations

import hashlib
import hmac
import json
import os
import re
from pathlib import Path

from fastapi import APIRouter, HTTPException, Request
from pydantic import BaseModel

from .. import db
from ..deps import current_user, get_settings
from ..services import billing as billing_service

router = APIRouter(tags=["billing"])
MAX_WEBHOOK_BYTES = 256 * 1024


@router.get("/api/v1/billing/plans")
def billing_plans(request: Request):
    """Catálogo público de planos/preços para o frontend (sem segredos)."""
    settings = get_settings(request)
    billing_service.ensure_tables()
    return {
        "plans": billing_service.plans_catalog(settings),
        "billing": billing_service.billing_status(settings),
    }


class CheckoutIn(BaseModel):
    plan_id: str


@router.post("/api/v1/billing/checkout/{provider}")
async def billing_checkout_provider(provider: str, payload: CheckoutIn,
                                    request: Request):
    user = current_user(request)
    settings = get_settings(request)
    plan_row = db.query_one("SELECT * FROM plans WHERE id = ?", (payload.plan_id,))
    if plan_row is None or payload.plan_id not in billing_service.PLAN_CATALOG:
        raise HTTPException(status_code=404, detail="Plano não encontrado.")
    plan = dict(plan_row)
    try:
        if provider == "stripe":
            return await billing_service.create_stripe_checkout(
                settings, plan, user["email"],
                str(request.base_url).rstrip("/"), user_id=int(user["id"]),
            )
        if provider == "mercadopago":
            return await billing_service.create_mercadopago_preference(
                settings, plan, user["email"], user_id=int(user["id"]),
            )
    except billing_service.BillingNotConfigured as exc:
        raise HTTPException(status_code=503, detail=str(exc)) from exc
    raise HTTPException(status_code=422, detail="Provedor de pagamento inválido.")


@router.get("/api/v1/billing/subscription")
def billing_subscription(request: Request):
    user = current_user(request)
    billing_service.ensure_tables()
    rows = db.query_all(
        "SELECT provider, external_id, plan_id, status, current_period_end,"
        " updated_at FROM subscriptions WHERE user_id = ? ORDER BY id DESC",
        (user["id"],),
    )
    return {
        "plan_id": user["plan_id"],
        "subscriptions": [dict(r) for r in rows],
        "billing": billing_service.billing_status(get_settings(request)),
    }


@router.post("/api/v1/webhooks/stripe")
async def stripe_webhook(request: Request):
    settings = get_settings(request)
    if not settings.stripe_webhook_secret:
        raise HTTPException(status_code=503, detail="Webhook Stripe não configurado.")
    body = await request.body()
    if len(body) > MAX_WEBHOOK_BYTES:
        raise HTTPException(status_code=413, detail="Payload muito grande.")
    try:
        event = json.loads(body or b"{}")
    except json.JSONDecodeError:
        raise HTTPException(status_code=400, detail="Payload inválido.")
    signature_valid: bool | None = None
    if settings.stripe_webhook_secret:
        signature_valid = billing_service.verify_stripe_signature(
            settings.stripe_webhook_secret,
            request.headers.get("stripe-signature"), body,
        )
        if not signature_valid:
            # Não gravar: ocuparia o event_id e descartaria o legítimo.
            raise HTTPException(status_code=400, detail="Assinatura inválida.")
    event_id = str(event.get("id") or hashlib.sha256(body).hexdigest())
    is_new, row_id = billing_service.record_event(
        "stripe", event_id, str(event.get("type") or ""), event, signature_valid,
    )
    if not is_new:
        return {"received": True, "duplicate": True}
    result = await billing_service.confirm_stripe_event(settings, event)
    billing_service.mark_event(
        row_id,
        "confirmed" if result.get("confirmed") else "pending_reconciliation",
        json.dumps(result, ensure_ascii=False),
    )
    return {"received": True, "duplicate": False,
            "confirmed": bool(result.get("confirmed"))}


@router.post("/api/v1/webhooks/mercadopago")
async def mercadopago_webhook(request: Request):
    settings = get_settings(request)
    if not settings.mercadopago_webhook_secret:
        raise HTTPException(status_code=503, detail="Webhook Mercado Pago não configurado.")
    body = await request.body()
    if len(body) > MAX_WEBHOOK_BYTES:
        raise HTTPException(status_code=413, detail="Payload muito grande.")
    try:
        payload = json.loads(body or b"{}")
    except json.JSONDecodeError:
        payload = {}
    data_id = (
        request.query_params.get("data.id")
        or str((payload.get("data") or {}).get("id") or "")
        or None
    )
    signature_valid: bool | None = None
    if settings.mercadopago_webhook_secret:
        signature_valid = billing_service.verify_mercadopago_signature(
            settings.mercadopago_webhook_secret,
            request.headers.get("x-signature"),
            request.headers.get("x-request-id"), data_id,
        )
        if not signature_valid:
            raise HTTPException(status_code=400, detail="Assinatura inválida.")
    topic = str(payload.get("type") or payload.get("topic")
                or request.query_params.get("type") or "")
    event_id = str(payload.get("id") or f"{topic}:{data_id}:"
                   f"{hashlib.sha256(body).hexdigest()[:16]}")
    is_new, row_id = billing_service.record_event(
        "mercadopago", event_id, topic, payload, signature_valid,
    )
    if not is_new:
        return {"received": True, "duplicate": True}
    result = await billing_service.confirm_mercadopago_event(settings, payload)
    billing_service.mark_event(
        row_id,
        "confirmed" if result.get("confirmed") else "pending_reconciliation",
        json.dumps(result, ensure_ascii=False),
    )
    return {"received": True, "duplicate": False,
            "confirmed": bool(result.get("confirmed"))}


class WebhookSecretIn(BaseModel):
    # Vazio quando a chave vem no header Authorization: Bearer (conector
    # do cofre da Muse injeta a credencial nesse header).
    secret: str = ""


@router.post("/api/v1/admin/webhook-secret/mercadopago")
def set_mercadopago_webhook_secret(payload: WebhookSecretIn, request: Request):
    """Grava a chave secreta do webhook MP no .env da VM, sem logar o valor.

    Rota de bootstrap para a chave chegar do cofre da Muse (conector
    custom.mercadopago-pandora-astra-webhook, bearer) sem passar pelo chat:
    - Se ainda NÃO há segredo configurado, aceita a primeira gravação
      (formato validado) e trava em seguida.
    - Se já há segredo, rotação exige o token de reconciliação no header
      X-Reconcile-Token (só existe no .env da VM).
    O valor nunca aparece em log, resposta ou erro. A validação de
    assinatura passa a valer na hora (settings em memória) e persiste no
    .env para os próximos restarts. Webhook continua sendo só dica:
    entitlement só após confirmação por API.
    """
    settings = get_settings(request)
    secret = (payload.secret or "").strip()
    if not secret:
        auth = request.headers.get("authorization", "")
        if auth.lower().startswith("bearer "):
            secret = auth[7:].strip()
    if not re.fullmatch(r"[A-Za-z0-9_\-\.]{16,256}", secret):
        raise HTTPException(status_code=422, detail="Formato de chave inválido.")
    # Sempre autenticado: token interno de reconciliação OU sessão OWNER.
    # Nunca bootstrap aberto (auditoria C1).
    token = request.headers.get("x-reconcile-token", "")
    token_ok = bool(settings.billing_reconcile_token and hmac.compare_digest(
        token, settings.billing_reconcile_token))
    if not token_ok:
        try:
            user = current_user(request)
        except HTTPException:
            raise HTTPException(
                status_code=401,
                detail="Configurar a chave exige proprietário ou token interno.")
        if user["role"] != "OWNER":
            raise HTTPException(
                status_code=403,
                detail="Configurar a chave exige proprietário ou token interno.")
    env_path = Path(os.environ.get("PANDORA_ENV_FILE", ".env"))
    lines = []
    if env_path.is_file():
        lines = [ln for ln in env_path.read_text(encoding="utf-8").splitlines()
                 if not ln.startswith("MERCADOPAGO_WEBHOOK_SECRET=")]
    lines.append(f"MERCADOPAGO_WEBHOOK_SECRET={secret}")
    tmp = env_path.with_suffix(".env.tmp")
    tmp.write_text("\n".join(lines) + "\n", encoding="utf-8")
    tmp.replace(env_path)
    os.environ["MERCADOPAGO_WEBHOOK_SECRET"] = secret
    object.__setattr__(settings, "mercadopago_webhook_secret", secret)
    return {"configured": True, "provider": "mercadopago",
            "signature_validation": "active"}


class ReconcileIn(BaseModel):
    provider: str  # "stripe" | "mercadopago"
    external_id: str
    plan_id: str
    status: str
    user_id: int | None = None
    email: str | None = None
    current_period_end: str | None = None


@router.post("/api/v1/billing/reconcile")
def billing_reconcile(payload: ReconcileIn, request: Request):
    """Entitlement a partir de fato JÁ confirmado por API fora do app.

    Quem chama (reconciliação Muse via conector Stripe/MP) verificou o
    pagamento/assinatura na API do provedor; aqui só aceita token interno
    configurado ou sessão OWNER. Idempotente por (provider, external_id).
    """
    settings = get_settings(request)
    token = request.headers.get("x-billing-token") or ""
    authorized = bool(
        settings.billing_reconcile_token
        and hmac.compare_digest(token, settings.billing_reconcile_token)
    )
    if not authorized:
        user = current_user(request)  # 401 se sem sessão
        if user["role"] != "OWNER":
            raise HTTPException(
                status_code=403,
                detail="Reconciliação exige token interno ou proprietário.",
            )
    if payload.provider not in ("stripe", "mercadopago"):
        raise HTTPException(status_code=422, detail="Provedor inválido.")
    result = billing_service.apply_confirmed_subscription(
        provider=payload.provider, external_id=payload.external_id,
        plan_id=payload.plan_id, status=payload.status,
        user_id=payload.user_id, email=payload.email,
        current_period_end=payload.current_period_end,
    )
    return {"reconciled": True, **result}


@router.get("/api/v1/billing/reconcile/state")
def billing_reconcile_state(request: Request):
    """Estado para o cron de reconciliação comparar (token interno/OWNER).

    Devolve assinaturas conhecidas e eventos pendentes — sem segredos.
    O cron confirma o fato na API do provedor (conector) e só empurra
    diferenças para POST /billing/reconcile.
    """
    settings = get_settings(request)
    token = request.headers.get("x-billing-token") or ""
    authorized = bool(
        settings.billing_reconcile_token
        and hmac.compare_digest(token, settings.billing_reconcile_token)
    )
    if not authorized:
        user = current_user(request)
        if user["role"] != "OWNER":
            raise HTTPException(
                status_code=403,
                detail="Reconciliação exige token interno ou proprietário.")
    billing_service.ensure_tables()
    subs = db.query_all(
        "SELECT provider, external_id, user_id, plan_id, status,"
        " current_period_end, updated_at FROM subscriptions ORDER BY id")
    pending = db.query_all(
        "SELECT provider, event_id, event_type, status, created_at"
        " FROM billing_events WHERE status = 'pending_reconciliation'"
        " ORDER BY id DESC LIMIT 50")
    return {"subscriptions": [dict(r) for r in subs],
            "pending_events": [dict(r) for r in pending],
            "billing": billing_service.billing_status(settings)}
