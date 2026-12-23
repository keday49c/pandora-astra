"""Adaptadores de pagamento (Mercado Pago e Stripe) — modo teste.

Só funcionam se as variáveis de ambiente e o preço do plano estiverem
configurados. Preços ainda não ativados pelo dono => BillingNotConfigured,
e a UI mantém os botões desabilitados com nota honesta. Nenhuma cobrança
real é feita por este código sem configuração explícita.
"""
from __future__ import annotations

import os

import httpx

from ..config import Settings


class BillingNotConfigured(Exception):
    pass


def plan_price_cents(plan_id: str) -> int | None:
    raw = os.environ.get(f"PANDORA_PRICE_{plan_id.upper()}_BRL_CENTS", "").strip()
    return int(raw) if raw.isdigit() and int(raw) > 0 else None


def billing_status(settings: Settings) -> dict:
    return {
        "mercadopago_configured": bool(settings.mercadopago_token),
        "stripe_configured": bool(settings.stripe_secret_key),
        "prices_active": any(
            plan_price_cents(p) for p in ("starter", "creator", "pro", "ultra", "business")
        ),
    }


async def create_mercadopago_preference(
    settings: Settings, plan: dict, payer_email: str
) -> dict:
    price = plan_price_cents(plan["id"])
    if not settings.mercadopago_token or price is None:
        raise BillingNotConfigured(
            "Pagamento em configuração: Mercado Pago e/ou preço do plano "
            "ainda não definidos."
        )
    payload = {
        "items": [{
            "title": f"{plan['name']} — assinatura mensal",
            "quantity": 1,
            "unit_price": price / 100,
            "currency_id": "BRL",
        }],
        "payer": {"email": payer_email},
        "external_reference": f"pandora-astra:{plan['id']}:{payer_email}",
    }
    async with httpx.AsyncClient(timeout=20.0) as client:
        resp = await client.post(
            "https://api.mercadopago.com/checkout/preferences",
            json=payload,
            headers={"Authorization": f"Bearer {settings.mercadopago_token}"},
        )
    if resp.status_code >= 400:
        raise BillingNotConfigured(
            f"Mercado Pago respondeu HTTP {resp.status_code} ao criar a preferência."
        )
    data = resp.json()
    return {"provider": "mercadopago", "checkout_url": data.get("init_point"),
            "preference_id": data.get("id")}


async def create_stripe_checkout(
    settings: Settings, plan: dict, payer_email: str, base_url: str
) -> dict:
    price = plan_price_cents(plan["id"])
    if not settings.stripe_secret_key or price is None:
        raise BillingNotConfigured(
            "Pagamento em configuração: Stripe e/ou preço do plano "
            "ainda não definidos."
        )
    form = {
        "mode": "subscription",
        "customer_email": payer_email,
        "success_url": f"{base_url}/?assinatura=sucesso",
        "cancel_url": f"{base_url}/?assinatura=cancelada",
        "line_items[0][quantity]": "1",
        "line_items[0][price_data][currency]": "brl",
        "line_items[0][price_data][unit_amount]": str(price),
        "line_items[0][price_data][recurring][interval]": "month",
        "line_items[0][price_data][product_data][name]": plan["name"],
    }
    async with httpx.AsyncClient(timeout=20.0) as client:
        resp = await client.post(
            "https://api.stripe.com/v1/checkout/sessions",
            data=form,
            headers={"Authorization": f"Bearer {settings.stripe_secret_key}"},
        )
    if resp.status_code >= 400:
        raise BillingNotConfigured(
            f"Stripe respondeu HTTP {resp.status_code} ao criar o checkout."
        )
    data = resp.json()
    return {"provider": "stripe", "checkout_url": data.get("url"),
            "session_id": data.get("id")}
