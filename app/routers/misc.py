"""Planos, consumo, tarefas, status do provedor e billing."""
from __future__ import annotations

import json

from fastapi import APIRouter, HTTPException, Request
from pydantic import BaseModel

from .. import db
from ..deps import current_user, get_settings, workspace_of
from ..security import now_iso
from ..services import ai as ai_service
from ..services import billing as billing_service
from ..services import governor
from ..services.quotas import (
    ai_used_today,
    daily_ai_limit,
    plan_for_user,
    storage_used_bytes,
    token_totals, effective_plan_id)

router = APIRouter(prefix="/api/v1", tags=["misc"])


@router.get("/plans")
def list_plans(request: Request):
    user = current_user(request)
    settings = get_settings(request)
    plans = []
    for row in db.query_all("SELECT * FROM plans ORDER BY daily_ai_messages"):
        plan = dict(row)
        price = billing_service.plan_price_cents(plan["id"])
        plan["price_brl_cents"] = price  # null = preço ainda não ativado
        plan["is_current"] = plan["id"] == effective_plan_id(user)
        plans.append(plan)
    return {"plans": plans, "billing": billing_service.billing_status(settings)}


@router.get("/usage")
def usage(request: Request):
    user = current_user(request)
    settings = get_settings(request)
    plan = plan_for_user(user)
    projects = db.query_one(
        "SELECT COUNT(*) AS c FROM projects WHERE owner_id = ?", (user["id"],)
    )["c"]
    conversations = db.query_one(
        "SELECT COUNT(*) AS c FROM conversations WHERE owner_id = ?", (user["id"],)
    )["c"]
    ledger = db.query_all(
        "SELECT kind, quantity, metadata, created_at FROM usage_ledger"
        " WHERE user_id = ? ORDER BY id DESC LIMIT 50",
        (user["id"],),
    )
    return {
        "plan": plan,
        "ai_messages_today": ai_used_today(user["id"]),
        "ai_daily_limit": daily_ai_limit(settings, user),
        "projects_used": projects,
        "projects_limit": plan["max_projects"],
        "storage_used_bytes": storage_used_bytes(user["id"]),
        "storage_limit_bytes": plan["storage_bytes"],
        "conversations": conversations,
        "tokens": token_totals(user["id"]),
        "ledger": [dict(r) for r in ledger],
    }


@router.get("/models")
def list_models(request: Request):
    """Implantação configurada (ou não configurada, honesto) e modos."""
    current_user(request)
    settings = get_settings(request)
    return {
        "provider": "azure_openai",
        "configured": settings.ai_configured,
        "deployment": settings.azure_deployment or None,
        "default_mode": ai_service.DEFAULT_MODE,
        "modes": [
            {
                "id": mode_id,
                "name": spec["name"],
                "description": spec["description"],
                "max_output_tokens": spec["max_output_tokens"],
            }
            for mode_id, spec in ai_service.MODES.items()
        ],
    }


@router.get("/jobs")
def list_jobs(request: Request):
    user = current_user(request)
    rows = db.query_all(
        "SELECT * FROM jobs WHERE user_id = ? ORDER BY id DESC LIMIT 100",
        (user["id"],),
    )
    return {"jobs": [dict(r) for r in rows]}


@router.get("/admin/resources")
def admin_resources(request: Request):
    """Monitor de recursos reais da máquina (somente OWNER)."""
    user = current_user(request)
    if user["role"] != "OWNER":
        raise HTTPException(status_code=403, detail="Somente o proprietário.")
    return governor.measure(get_settings(request).data_dir)


@router.get("/providers/status")
def providers_status(request: Request):
    current_user(request)
    settings = get_settings(request)
    last = db.query_one(
        "SELECT value FROM app_state WHERE key = 'provider_last_validation'"
    )
    return {
        "provider": "azure_openai",
        "status": "configured" if settings.ai_configured else "not_configured",
        "endpoint_configured": bool(settings.azure_endpoint),
        "deployment": settings.azure_deployment or None,
        "auth_mode": (
            "api_key" if settings.azure_api_key
            else "managed_identity" if settings.azure_use_managed_identity
            else None
        ),
        "last_validation": json.loads(last["value"]) if last else None,
        "billing": billing_service.billing_status(settings),
    }


@router.post("/providers/validate")
async def providers_validate(request: Request):
    user = current_user(request)
    if user["role"] != "OWNER":
        raise HTTPException(
            status_code=403, detail="Apenas o proprietário pode validar o provedor."
        )
    settings = get_settings(request)
    try:
        result = await ai_service.validate_provider(settings)
        record = {"ok": True, "checked_at": now_iso(), **result}
    except (ai_service.ProviderNotConfigured, ai_service.ProviderError) as exc:
        record = {"ok": False, "checked_at": now_iso(), "error": str(exc)}
        db.execute(
            "INSERT INTO app_state (key, value) VALUES ('provider_last_validation', ?)"
            " ON CONFLICT(key) DO UPDATE SET value = excluded.value",
            (json.dumps(record, ensure_ascii=False),),
        )
        raise HTTPException(status_code=503, detail=str(exc)) from exc
    db.execute(
        "INSERT INTO app_state (key, value) VALUES ('provider_last_validation', ?)"
        " ON CONFLICT(key) DO UPDATE SET value = excluded.value",
        (json.dumps(record, ensure_ascii=False),),
    )
    return {"validation": record}


class CheckoutIn(BaseModel):
    plan_id: str
    provider: str  # "mercadopago" | "stripe"


@router.post("/billing/checkout")
async def billing_checkout(payload: CheckoutIn, request: Request):
    user = current_user(request)
    settings = get_settings(request)
    plan_row = db.query_one("SELECT * FROM plans WHERE id = ?", (payload.plan_id,))
    if plan_row is None:
        raise HTTPException(status_code=404, detail="Plano não encontrado.")
    plan = dict(plan_row)
    try:
        if payload.provider == "mercadopago":
            return await billing_service.create_mercadopago_preference(
                settings, plan, user["email"]
            )
        if payload.provider == "stripe":
            return await billing_service.create_stripe_checkout(
                settings, plan, user["email"], str(request.base_url).rstrip("/")
            )
        raise HTTPException(status_code=422, detail="Provedor de pagamento inválido.")
    except billing_service.BillingNotConfigured as exc:
        raise HTTPException(status_code=503, detail=str(exc)) from exc
