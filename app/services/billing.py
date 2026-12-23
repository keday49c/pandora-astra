"""Assinaturas Pandora Astra — Mercado Pago (BRL) e Stripe (USD).

Preços aprovados pelo David em 2026-12-23 13:27 -03 (prices_active=True):
Starter R$19,90/US$4,90 · Creator R$49,90/US$9,90 · Pro R$99,90/US$19,90 ·
Ultra R$199,90/US$39,90 · Business R$499,90/US$99,90 por mês.

Desenho sem segredo na VM/repo:
- Stripe: produtos/preços/Payment Links PRÓPRIOS do Pandora Astra já criados
  na conta Stripe do David (metadata app=pandora_astra; IDs públicos abaixo,
  sobrescrevíveis por env). Checkout = link público pré-criado +
  client_reference_id=pandora_astra:{user_id}:{plan_id} + prefilled_email.
  Nenhuma chave Stripe precisa existir na VM para vender.
- Mercado Pago: aplicação própria "Pandora Astra" (ID público
  7320665855057893) criada em 2026-12-23; 5 planos de assinatura BRL
  ativos com IDs públicos no catálogo abaixo (sobrescrevíveis por
  PANDORA_MP_PLAN_<PLAN>). Checkout = init_point público do plano, SEM
  token na VM: o Access Token fica no cofre da Muse (conector
  custom.mercadopago-pandora-astra) e a confirmação de assinatura é por
  reconciliação API externa a cada 15 min. Nunca reutilizar chaves
  Gaia/Shezeni.
- Webhook é DICA, nunca marca pago sozinho: o evento é registrado de forma
  idempotente e o entitlement (plano + cotas) só muda após confirmação por
  API do provedor (quando há chave própria configurada) ou por reconciliação
  externa verificada (Muse via conector -> POST /billing/reconcile com token
  interno ou sessão OWNER).
- Assinatura de webhook verificada quando o segredo está configurado
  (STRIPE_WEBHOOK_SECRET / MERCADOPAGO_WEBHOOK_SECRET, só em config
  protegida fora do repo); assinatura inválida = recusado.
"""
from __future__ import annotations

import hashlib
import hmac
import json
import os
import re
import time
import urllib.parse

import httpx

from .. import db
from ..config import Settings
from ..security import now_iso


class BillingNotConfigured(Exception):
    pass


# Catálogo aprovado. IDs Stripe são públicos (produto/preço/link), criados
# em 2026-12-23 via conector Stripe da Muse na conta do David, sem cobrança.
PLAN_CATALOG: dict[str, dict] = {
    "starter": {
        "name": "Pandora Astra Starter", "price_brl_cents": 1990,
        "price_usd_cents": 490,
        "stripe_product_id": "prod_Vrbb8LG47zgaEv",
        "stripe_price_id": "price_1UpsOkQvWqPHe8qG4vDgFBMy",
        "stripe_payment_link_id": "plink_1UpsOmQvWqPHe8qGcbrJr1hw",
        "stripe_payment_link_url": "https://buy.stripe.com/bJeeVfgwSbuZcRRgXygnK1d",
        "mercadopago_plan_id": "22accff9e91a46b29d2ddb645455594e",
    },
    "creator": {
        "name": "Pandora Astra Creator", "price_brl_cents": 4990,
        "price_usd_cents": 990,
        "stripe_product_id": "prod_VrbcIUek7AQfuM",
        "stripe_price_id": "price_1UpsOqQvWqPHe8qGQfdfvQfI",
        "stripe_payment_link_id": "plink_1UpsOrQvWqPHe8qG1ZATxOQn",
        "stripe_payment_link_url": "https://buy.stripe.com/aFa28tdkGeHbeZZePqgnK1e",
        "mercadopago_plan_id": "a1fe1190e87a46c4a2473ef910e01c53",
    },
    "pro": {
        "name": "Pandora Astra Pro", "price_brl_cents": 9990,
        "price_usd_cents": 1990,
        "stripe_product_id": "prod_VrbcuumlcE5aGv",
        "stripe_price_id": "price_1UpsOvQvWqPHe8qGEkP6DNV0",
        "stripe_payment_link_id": "plink_1UpsOwQvWqPHe8qG3SodsRJv",
        "stripe_payment_link_url": "https://buy.stripe.com/5kQ4gB5SefLfaJJ4aMgnK1f",
        "mercadopago_plan_id": "cbe1e9d8d703468f9bc1400c864d7e38",
    },
    "ultra": {
        "name": "Pandora Astra Ultra", "price_brl_cents": 19990,
        "price_usd_cents": 3990,
        "stripe_product_id": "prod_Vrbc7UTHEdEwpx",
        "stripe_price_id": "price_1UpsP0QvWqPHe8qGSX3CcGuO",
        "stripe_payment_link_id": "plink_1UpsP1QvWqPHe8qG6uxXmwcO",
        "stripe_payment_link_url": "https://buy.stripe.com/4gMfZjbcycz3cRR9v6gnK1g",
        "mercadopago_plan_id": "c67b7dbcec324f72a1170cbda73bc8f7",
    },
    "business": {
        "name": "Pandora Astra Business", "price_brl_cents": 49990,
        "price_usd_cents": 9990,
        "stripe_product_id": "prod_VrbcJCYbcHj1uO",
        "stripe_price_id": "price_1UpsP5QvWqPHe8qGSgq3vTGe",
        "stripe_payment_link_id": "plink_1UpsP7QvWqPHe8qGU2tEG1S3",
        "stripe_payment_link_url": "https://buy.stripe.com/aFa9AVbcydD7aJJazagnK1h",
        "mercadopago_plan_id": "db419220908d46a2806ee20ebb553665",
    },
}
PLAN_IDS = tuple(PLAN_CATALOG)


def plan_price_cents(plan_id: str) -> int | None:
    """Preço BRL em centavos (env sobrescreve o catálogo aprovado)."""
    if plan_id == "free":
        return 0
    raw = os.environ.get(f"PANDORA_PRICE_{plan_id.upper()}_BRL_CENTS", "").strip()
    if raw.isdigit() and int(raw) > 0:
        return int(raw)
    try:
        row = db.query_one("SELECT price_brl_cents FROM plans WHERE id=?", (plan_id,))
        if row is not None and row["price_brl_cents"] is not None:
            return int(row["price_brl_cents"])
    except Exception:
        pass
    plan = PLAN_CATALOG.get(plan_id)
    return plan["price_brl_cents"] if plan else None


def plan_price_usd_cents(plan_id: str) -> int | None:
    if plan_id == "free":
        return 0
    raw = os.environ.get(f"PANDORA_PRICE_{plan_id.upper()}_USD_CENTS", "").strip()
    if raw.isdigit() and int(raw) > 0:
        return int(raw)
    try:
        row = db.query_one("SELECT price_usd_cents FROM plans WHERE id=?", (plan_id,))
        if row is not None and row["price_usd_cents"] is not None:
            return int(row["price_usd_cents"])
    except Exception:
        pass
    plan = PLAN_CATALOG.get(plan_id)
    return plan["price_usd_cents"] if plan else None


def stripe_link_url(plan_id: str) -> str | None:
    env = os.environ.get(f"PANDORA_STRIPE_LINK_{plan_id.upper()}", "").strip()
    if env:
        return env
    plan = PLAN_CATALOG.get(plan_id)
    return plan["stripe_payment_link_url"] if plan else None


def mercadopago_plan_id(plan_id: str) -> str | None:
    """ID público do plano de assinatura MP (aplicação própria Pandora Astra)."""
    env = os.environ.get(f"PANDORA_MP_PLAN_{plan_id.upper()}", "").strip()
    if env:
        return env
    plan = PLAN_CATALOG.get(plan_id)
    return plan.get("mercadopago_plan_id") if plan else None


def billing_status(settings: Settings) -> dict:
    return {
        # Stripe vende via links públicos próprios: configurado sem chave na VM.
        "stripe_configured": all(stripe_link_url(p) for p in PLAN_IDS),
        "stripe_links_configured": all(stripe_link_url(p) for p in PLAN_IDS),
        # MP só quando a aplicação própria existir e os planos forem criados.
        "mercadopago_configured": all(mercadopago_plan_id(p) for p in PLAN_IDS),
        "mercadopago_plans_configured": all(
            mercadopago_plan_id(p) for p in PLAN_IDS
        ),
        "prices_active": True,
        "currency_by_provider": {"mercadopago": "BRL", "stripe": "USD"},
    }


def plans_catalog(settings: Settings) -> list[dict]:
    """Dados de planos para o frontend (sem segredos)."""
    quotas = {
        row["id"]: dict(row)
        for row in db.query_all("SELECT * FROM plans")
    }
    out = []
    free_q = quotas.get("free", {})
    out.append({
        "id": "free", "name": "Pandora Astra Free",
        "price_brl_cents": 0, "price_usd_cents": 0, "interval": "month",
        "daily_ai_messages": free_q.get("daily_ai_messages", 5),
        "max_projects": free_q.get("max_projects", 1),
        "storage_bytes": free_q.get("storage_bytes", 20 * 1024 * 1024),
        "providers": {
            "stripe": {"currency": "USD", "available": False, "price_id": None},
            "mercadopago": {"currency": "BRL", "available": False,
                            "preapproval_plan_id": None},
        },
    })
    for plan_id in PLAN_IDS:
        spec = PLAN_CATALOG[plan_id]
        quota = quotas.get(plan_id, {})
        out.append({
            "id": plan_id,
            "name": spec["name"],
            "price_brl_cents": plan_price_cents(plan_id),
            "price_usd_cents": plan_price_usd_cents(plan_id),
            "interval": "month",
            "daily_ai_messages": quota.get("daily_ai_messages"),
            "max_projects": quota.get("max_projects"),
            "storage_bytes": quota.get("storage_bytes"),
            "providers": {
                "stripe": {
                    "currency": "USD",
                    "available": bool(stripe_link_url(plan_id)),
                    "price_id": spec["stripe_price_id"],
                },
                "mercadopago": {
                    "currency": "BRL",
                    "available": bool(mercadopago_plan_id(plan_id)),
                    "preapproval_plan_id": mercadopago_plan_id(plan_id),
                },
            },
        })
    return out


# ---------------------------------------------------------------- tabelas
_TABLES = [
    """CREATE TABLE IF NOT EXISTS billing_events (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        provider TEXT NOT NULL,
        event_id TEXT NOT NULL,
        event_type TEXT NOT NULL DEFAULT '',
        payload TEXT NOT NULL DEFAULT '{}',
        signature_valid INTEGER,
        status TEXT NOT NULL DEFAULT 'pending_reconciliation',
        detail TEXT NOT NULL DEFAULT '',
        created_at TEXT NOT NULL,
        processed_at TEXT,
        UNIQUE (provider, event_id)
    )""",
    """CREATE TABLE IF NOT EXISTS subscriptions (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        user_id INTEGER NOT NULL REFERENCES users(id),
        provider TEXT NOT NULL,
        external_id TEXT NOT NULL,
        plan_id TEXT NOT NULL,
        status TEXT NOT NULL,
        current_period_end TEXT,
        created_at TEXT NOT NULL,
        updated_at TEXT NOT NULL,
        UNIQUE (provider, external_id)
    )""",
    """CREATE TABLE IF NOT EXISTS billing_intents (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        user_id INTEGER REFERENCES users(id),
        plan_id TEXT NOT NULL,
        provider TEXT NOT NULL,
        reference TEXT NOT NULL UNIQUE,
        status TEXT NOT NULL DEFAULT 'created',
        created_at TEXT NOT NULL
    )""",
]
_tables_ready_for: int | None = None


def ensure_tables() -> None:
    # Tabelas de billing vivem aqui (não em db.py): criação aditiva e
    # idempotente, uma vez por conexão (testes trocam o banco).
    global _tables_ready_for
    conn_id = id(db.get_conn())
    if _tables_ready_for == conn_id:
        return
    for stmt in _TABLES:
        db.execute(stmt)
    _tables_ready_for = conn_id


# ---------------------------------------------------------------- checkout
def _reference(user_id: int | None, plan_id: str) -> str:
    return f"pandora_astra:{user_id or 0}:{plan_id}"


def parse_reference(reference: str | None) -> tuple[int | None, str | None]:
    if not reference:
        return None, None
    parts = reference.split(":")
    if len(parts) == 3 and parts[0] == "pandora_astra" and parts[2] in PLAN_CATALOG:
        try:
            user_id = int(parts[1]) or None
        except ValueError:
            user_id = None
        return user_id, parts[2]
    return None, None


def _record_intent(user_id: int | None, plan_id: str, provider: str) -> str:
    ensure_tables()
    reference = _reference(user_id, plan_id)
    db.execute(
        "INSERT OR IGNORE INTO billing_intents"
        " (user_id, plan_id, provider, reference, created_at) VALUES (?, ?, ?, ?, ?)",
        (user_id, plan_id, provider, reference, now_iso()),
    )
    return reference


async def create_stripe_checkout(
    settings: Settings, plan: dict, payer_email: str, base_url: str = "",
    user_id: int | None = None,
) -> dict:
    """Checkout Stripe USD: link público próprio (sem chave na VM).

    Se uma chave própria do Pandora Astra estiver configurada E
    PANDORA_STRIPE_CHECKOUT_MODE=api, cria Checkout Session via API com o
    price_id do catálogo. Nunca usa chave de outro projeto.
    """
    plan_id = plan["id"]
    if plan_id not in PLAN_CATALOG:
        raise BillingNotConfigured("Plano desconhecido.")
    reference = _record_intent(user_id, plan_id, "stripe")
    mode = os.environ.get("PANDORA_STRIPE_CHECKOUT_MODE", "link").strip().lower()
    if mode == "api" and settings.stripe_secret_key:
        form = {
            "mode": "subscription",
            "customer_email": payer_email,
            "client_reference_id": reference,
            "success_url": f"{base_url or settings.public_base_url}/?assinatura=sucesso",
            "cancel_url": f"{base_url or settings.public_base_url}/?assinatura=cancelada",
            "line_items[0][quantity]": "1",
            "line_items[0][price]": PLAN_CATALOG[plan_id]["stripe_price_id"],
            "metadata[app]": "pandora_astra",
            "metadata[plan_id]": plan_id,
            "subscription_data[metadata][app]": "pandora_astra",
            "subscription_data[metadata][plan_id]": plan_id,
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
                "session_id": data.get("id"), "reference": reference,
                "currency": "USD", "price_usd_cents": plan_price_usd_cents(plan_id)}
    link = stripe_link_url(plan_id)
    if not link:
        raise BillingNotConfigured(
            "Pagamento em configuração: link Stripe do plano ainda não definido."
        )
    query = urllib.parse.urlencode({
        "client_reference_id": reference,
        "prefilled_email": payer_email,
    })
    return {"provider": "stripe", "checkout_url": f"{link}?{query}",
            "payment_link_id": PLAN_CATALOG[plan_id]["stripe_payment_link_id"],
            "reference": reference, "currency": "USD",
            "price_usd_cents": plan_price_usd_cents(plan_id)}


async def create_mercadopago_preference(
    settings: Settings, plan: dict, payer_email: str,
    user_id: int | None = None,
) -> dict:
    """Assinatura MP BRL via plano (preapproval) da aplicação própria.

    Sem PANDORA_MP_PLAN_<PLAN> configurado responde 503 honesto: a aplicação
    própria "Pandora Astra" ainda precisa ser criada no painel Developers.
    Com token próprio configurado, cria a preapproval pendente e devolve o
    init_point; só com o id do plano, devolve o link público de assinatura.
    """
    plan_id = plan["id"]
    if plan_id not in PLAN_CATALOG:
        raise BillingNotConfigured("Plano desconhecido.")
    mp_plan = mercadopago_plan_id(plan_id)
    if not mp_plan:
        raise BillingNotConfigured(
            "Pagamento em configuração: aplicação/plano Mercado Pago do "
            "Pandora Astra ainda não criados. Use Stripe (USD) por enquanto."
        )
    reference = _record_intent(user_id, plan_id, "mercadopago")
    if settings.mercadopago_token:
        payload = {
            "preapproval_plan_id": mp_plan,
            "payer_email": payer_email,
            "back_url": f"{settings.public_base_url}/?assinatura=retorno",
            "external_reference": reference,
            "reason": f"{PLAN_CATALOG[plan_id]['name']} — assinatura mensal",
        }
        async with httpx.AsyncClient(timeout=20.0) as client:
            resp = await client.post(
                "https://api.mercadopago.com/preapproval",
                json=payload,
                headers={"Authorization": f"Bearer {settings.mercadopago_token}"},
            )
        if resp.status_code >= 400:
            raise BillingNotConfigured(
                f"Mercado Pago respondeu HTTP {resp.status_code} ao criar a assinatura."
            )
        data = resp.json()
        return {"provider": "mercadopago", "checkout_url": data.get("init_point"),
                "preapproval_id": data.get("id"), "reference": reference,
                "currency": "BRL", "price_brl_cents": plan_price_cents(plan_id)}
    query = urllib.parse.urlencode({"preapproval_plan_id": mp_plan})
    return {
        "provider": "mercadopago",
        "checkout_url": f"https://www.mercadopago.com.br/subscriptions/checkout?{query}",
        "preapproval_plan_id": mp_plan, "reference": reference,
        "currency": "BRL", "price_brl_cents": plan_price_cents(plan_id),
    }


# ------------------------------------------------------- assinatura webhook
def verify_stripe_signature(
    secret: str, header: str | None, body: bytes, tolerance: int = 300,
    now: float | None = None,
) -> bool:
    if not secret or not header:
        return False
    parts = dict(
        item.split("=", 1) for item in header.split(",") if "=" in item
    )
    timestamp, signature = parts.get("t"), parts.get("v1")
    if not timestamp or not signature:
        return False
    try:
        ts = int(timestamp)
    except ValueError:
        return False
    if abs((now if now is not None else time.time()) - ts) > tolerance:
        return False
    expected = hmac.new(
        secret.encode(), f"{timestamp}.".encode() + body, hashlib.sha256
    ).hexdigest()
    return hmac.compare_digest(expected, signature)


def verify_mercadopago_signature(
    secret: str, header: str | None, request_id: str | None, data_id: str | None,
) -> bool:
    if not secret or not header or not data_id:
        return False
    parts = dict(
        item.split("=", 1) for item in header.split(",") if "=" in item
    )
    ts, signature = parts.get("ts"), parts.get("v1")
    if not ts or not signature:
        return False
    try:
        ts_int = int(ts)
    except ValueError:
        return False
    # MP envia ts em segundos ou milissegundos conforme a integração.
    ts_seconds = ts_int / 1000 if ts_int > 10_000_000_000 else ts_int
    if abs(time.time() - ts_seconds) > 300:
        return False
    manifest = f"id:{str(data_id).lower()};request-id:{request_id or ''};ts:{ts};"
    expected = hmac.new(
        secret.encode(), manifest.encode(), hashlib.sha256
    ).hexdigest()
    return hmac.compare_digest(expected, signature)


# ------------------------------------------------------------- entitlement
ACTIVE_STATUSES = {"active", "trialing", "authorized", "approved", "paid"}
ENDED_STATUSES = {"canceled", "cancelled", "deleted", "expired", "paused",
                  "refunded", "rejected", "unpaid", "incomplete_expired",
                  "chargeback"}


def _find_user(user_id: int | None, email: str | None):
    if user_id:
        row = db.query_one("SELECT * FROM users WHERE id = ?", (user_id,))
        if row:
            return row
    if email:
        return db.query_one(
            "SELECT * FROM users WHERE lower(email) = lower(?)", (email,)
        )
    return None


def apply_confirmed_subscription(
    *, provider: str, external_id: str, plan_id: str, status: str,
    user_id: int | None = None, email: str | None = None,
    current_period_end: str | None = None,
) -> dict:
    """Aplica entitlement SOMENTE a partir de fato confirmado por API.

    Idempotente por (provider, external_id): repetir o mesmo fato não muda
    nada. Status ativo -> plano do usuário vira o plano assinado (cotas do
    plano valem na hora, pois quotas.py lê users.plan_id). Cancelamento
    confirmado -> volta para starter. past_due mantém o plano (carência) e
    só registra o status.
    """
    ensure_tables()
    existing = db.query_one(
        "SELECT * FROM subscriptions WHERE provider = ? AND external_id = ?",
        (provider, external_id),
    )
    if plan_id not in PLAN_CATALOG and existing:
        plan_id = existing["plan_id"]
    if plan_id not in PLAN_CATALOG:
        return {"applied": False, "reason": "unknown_plan"}
    user = _find_user(user_id, email)
    if user is None and existing:
        user = _find_user(int(existing["user_id"]), None)
    if user is None:
        return {"applied": False, "reason": "user_not_found"}
    status = (status or "").strip().lower()
    if (
        existing
        and existing["status"] == status
        and existing["plan_id"] == plan_id
        and existing["user_id"] == user["id"]
    ):
        return {"applied": False, "reason": "duplicate", "user_id": user["id"],
                "plan_id": user["plan_id"], "status": status}
    now = now_iso()
    if existing:
        db.execute(
            "UPDATE subscriptions SET user_id = ?, plan_id = ?, status = ?,"
            " current_period_end = ?, updated_at = ? WHERE id = ?",
            (user["id"], plan_id, status, current_period_end, now, existing["id"]),
        )
    else:
        db.execute(
            "INSERT INTO subscriptions (user_id, provider, external_id, plan_id,"
            " status, current_period_end, created_at, updated_at)"
            " VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
            (user["id"], provider, external_id, plan_id, status,
             current_period_end, now, now),
        )
    new_plan = None
    if status in ACTIVE_STATUSES:
        new_plan = plan_id
    elif status in ENDED_STATUSES:
        # Só rebaixa se não restar outra assinatura ativa do usuário.
        other = db.query_one(
            "SELECT plan_id FROM subscriptions WHERE user_id = ?"
            " AND status IN ('active','trialing','authorized','approved','paid')"
            " ORDER BY id DESC LIMIT 1", (user["id"],))
        new_plan = other["plan_id"] if other else "free"
    if new_plan and user["plan_id"] != new_plan:
        db.execute(
            "UPDATE users SET plan_id = ? WHERE id = ?", (new_plan, user["id"])
        )
    db.execute(
        "UPDATE billing_intents SET status = ? WHERE reference = ?",
        (status, _reference(user["id"], plan_id)),
    )
    return {"applied": True, "user_id": user["id"],
            "plan_id": new_plan or user["plan_id"], "status": status}


def record_event(
    provider: str, event_id: str, event_type: str, payload: dict,
    signature_valid: bool | None,
) -> tuple[bool, int | None]:
    """Registra evento de webhook idempotente. Retorna (novo?, id)."""
    ensure_tables()
    # INSERT OR IGNORE + rowcount via lastrowid: duplicado concorrente
    # nunca vira IntegrityError 500 nem envenena a idempotência.
    from .. import db as _db
    with _db._lock:
        conn = _db.get_conn()
        cur = conn.execute(
            "INSERT OR IGNORE INTO billing_events"
            " (provider, event_id, event_type, payload, signature_valid,"
            "  status, created_at) VALUES (?, ?, ?, ?, ?, ?, ?)",
            (provider, event_id, event_type,
             json.dumps(payload, ensure_ascii=False)[:20000],
             None if signature_valid is None else int(signature_valid),
             "pending_reconciliation", now_iso()))
        conn.commit()
        if cur.rowcount == 1:
            return True, int(cur.lastrowid)
    existing = db.query_one(
        "SELECT id FROM billing_events WHERE provider = ? AND event_id = ?",
        (provider, event_id))
    return False, int(existing["id"]) if existing else None


def mark_event(row_id: int | None, status: str, detail: str = "") -> None:
    if row_id is None:
        return
    ensure_tables()
    db.execute(
        "UPDATE billing_events SET status = ?, detail = ?, processed_at = ?"
        " WHERE id = ?",
        (status, detail[:500], now_iso(), row_id),
    )


# ------------------------------------------- confirmação por API (provedor)
def _safe_provider_id(value) -> str | None:
    text = str(value or "")
    return text if re.fullmatch(r"[A-Za-z0-9_\-]{1,128}", text) else None


async def fetch_stripe_object(settings: Settings, path: str) -> dict | None:
    """GET na API Stripe com a chave PRÓPRIA configurada (se houver)."""
    if not settings.stripe_secret_key:
        return None
    async with httpx.AsyncClient(timeout=20.0) as client:
        resp = await client.get(
            f"https://api.stripe.com{path}",
            headers={"Authorization": f"Bearer {settings.stripe_secret_key}"},
        )
    return resp.json() if resp.status_code < 400 else None


async def fetch_mercadopago_object(settings: Settings, path: str) -> dict | None:
    if not settings.mercadopago_token:
        return None
    async with httpx.AsyncClient(timeout=20.0) as client:
        resp = await client.get(
            f"https://api.mercadopago.com{path}",
            headers={"Authorization": f"Bearer {settings.mercadopago_token}"},
        )
    return resp.json() if resp.status_code < 400 else None


async def confirm_stripe_event(settings: Settings, event: dict) -> dict:
    """Confirma o fato na API Stripe; sem chave, fica pendente p/ reconciliação."""
    obj = (event.get("data") or {}).get("object") or {}
    event_type = event.get("type", "")
    if event_type == "checkout.session.completed":
        session_id = _safe_provider_id(obj.get("id"))
        if not session_id:
            return {"confirmed": False, "reason": "invalid_id"}
        session = await fetch_stripe_object(
            settings, f"/v1/checkout/sessions/{session_id}"
        )
        if session is None:
            return {"confirmed": False, "reason": "api_unavailable"}
        if session.get("payment_status") != "paid":
            return {"confirmed": False, "reason": "not_paid"}
        metadata = session.get("metadata") or {}
        if metadata.get("app") not in (None, "pandora_astra"):
            return {"confirmed": False, "reason": "other_app"}
        user_id, ref_plan = parse_reference(session.get("client_reference_id"))
        # Plano deriva do valor/moeda pagos, nunca só da referência
        # editável pelo pagador. Divergência = não concede.
        amount = session.get("amount_total")
        currency = str(session.get("currency") or "").lower()
        plan_id = None
        for candidate, spec in PLAN_CATALOG.items():
            if currency == "usd" and amount == spec["price_usd_cents"]:
                plan_id = candidate
                break
        if plan_id is None:
            return {"confirmed": False, "reason": "amount_mismatch"}
        if ref_plan and ref_plan != plan_id:
            return {"confirmed": False, "reason": "plan_mismatch"}
        if metadata.get("plan_id") and metadata["plan_id"] != plan_id:
            return {"confirmed": False, "reason": "plan_mismatch"}
        email = (session.get("customer_details") or {}).get("email") or session.get(
            "customer_email"
        )
        external_id = session.get("subscription") or session.get("id")
        result = apply_confirmed_subscription(
            provider="stripe", external_id=str(external_id), plan_id=plan_id or "",
            status="active", user_id=user_id, email=email,
        )
        return {"confirmed": True, **result}
    if event_type in ("customer.subscription.updated",
                      "customer.subscription.deleted",
                      "invoice.paid", "invoice.payment_failed"):
        sub_id = obj.get("id") if event_type.startswith("customer.") else obj.get("subscription")
        sub_id = _safe_provider_id(sub_id)
        if not sub_id:
            return {"confirmed": False, "reason": "no_subscription"}
        sub = await fetch_stripe_object(settings, f"/v1/subscriptions/{sub_id}")
        if sub is None:
            return {"confirmed": False, "reason": "api_unavailable"}
        metadata = sub.get("metadata") or {}
        if metadata.get("app") not in (None, "pandora_astra"):
            return {"confirmed": False, "reason": "other_app"}
        status = sub.get("status", "")
        if event_type == "customer.subscription.deleted":
            status = "canceled"
        result = apply_confirmed_subscription(
            provider="stripe", external_id=str(sub_id),
            plan_id=metadata.get("plan_id") or "", status=status,
            email=(sub.get("customer_email") or None),
            current_period_end=str(sub.get("current_period_end") or "") or None,
        )
        return {"confirmed": True, **result}
    return {"confirmed": False, "reason": "ignored_type"}


async def confirm_mercadopago_event(settings: Settings, payload: dict) -> dict:
    """Confirma na API MP (preapproval/pagamento); sem token, pendente."""
    data_id = _safe_provider_id((payload.get("data") or {}).get("id")) or ""
    topic = payload.get("type") or payload.get("topic") or ""
    if not data_id:
        return {"confirmed": False, "reason": "no_data_id"}
    if "authorized_payment" in topic:
        # data.id é o pagamento autorizado, não a assinatura: buscar o
        # authorized_payment e só então a preapproval dele.
        payment = await fetch_mercadopago_object(
            settings, f"/authorized_payments/{data_id}"
        )
        if payment is None:
            return {"confirmed": False, "reason": "api_unavailable"}
        preapproval_id = str(payment.get("preapproval_id") or "")
        if not preapproval_id:
            return {"confirmed": False, "reason": "no_preapproval"}
        obj = await fetch_mercadopago_object(
            settings, f"/preapproval/{preapproval_id}"
        )
        if obj is None:
            return {"confirmed": False, "reason": "api_unavailable"}
        user_id, plan_id = parse_reference(obj.get("external_reference"))
        status = obj.get("status", "")
        if payment.get("status") in ("rejected", "cancelled", "refunded"):
            status = payment["status"]
        result = apply_confirmed_subscription(
            provider="mercadopago", external_id=preapproval_id,
            plan_id=plan_id or "", status=status, user_id=user_id,
            email=obj.get("payer_email"),
            current_period_end=obj.get("next_payment_date"),
        )
        return {"confirmed": True, **result}
    if "preapproval" in topic or "subscription" in topic:
        obj = await fetch_mercadopago_object(settings, f"/preapproval/{data_id}")
        if obj is None:
            return {"confirmed": False, "reason": "api_unavailable"}
        user_id, plan_id = parse_reference(obj.get("external_reference"))
        result = apply_confirmed_subscription(
            provider="mercadopago", external_id=data_id, plan_id=plan_id or "",
            status=obj.get("status", ""), user_id=user_id,
            email=obj.get("payer_email"),
            current_period_end=obj.get("next_payment_date"),
        )
        return {"confirmed": True, **result}
    if topic == "payment":
        obj = await fetch_mercadopago_object(settings, f"/v1/payments/{data_id}")
        if obj is None:
            return {"confirmed": False, "reason": "api_unavailable"}
        user_id, plan_id = parse_reference(obj.get("external_reference"))
        status = "active" if obj.get("status") == "approved" else obj.get("status", "")
        result = apply_confirmed_subscription(
            provider="mercadopago",
            external_id=str(obj.get("preapproval_id") or data_id),
            plan_id=plan_id or "", status=status, user_id=user_id,
            email=(obj.get("payer") or {}).get("email"),
        )
        return {"confirmed": True, **result}
    return {"confirmed": False, "reason": "ignored_type"}
