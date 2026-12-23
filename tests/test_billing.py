"""Billing Pandora Astra: preços aprovados, checkout, webhooks, entitlement.

Regras provadas: webhook assinado aceito como dica, assinatura inválida
recusada, idempotência, entitlement só após confirmação por API/reconciliação.
Nenhuma cobrança real: confirmações de API são simuladas (monkeypatch).
"""
import hashlib
import hmac
import json
import time

import pytest
from fastapi.testclient import TestClient

from app.main import create_app
from app.services import billing as billing_service
from tests.conftest import make_settings, register

STRIPE_SECRET = "whsec_test_pandora"
MP_SECRET = "mp_test_secret_pandora"
RECONCILE_TOKEN = "reconcile-test-token"


@pytest.fixture()
def billing_client(tmp_path):
    settings = make_settings(
        tmp_path,
        stripe_webhook_secret=STRIPE_SECRET,
        mercadopago_webhook_secret=MP_SECRET,
        billing_reconcile_token=RECONCILE_TOKEN,
    )
    with TestClient(create_app(settings)) as c:
        register(c)
        yield c


def stripe_event(event_id="evt_test_1", user_id=1, plan_id="pro"):
    return {
        "id": event_id,
        "type": "checkout.session.completed",
        "data": {"object": {
            "id": "cs_test_123",
            "client_reference_id": f"pandora_astra:{user_id}:{plan_id}",
            "payment_status": "paid",
            "status": "complete",
            "amount_total": 1990,
            "currency": "usd",
            "subscription": "sub_test_123",
            "customer_details": {"email": "dono@exemplo.com"},
            "metadata": {"app": "pandora_astra", "plan_id": plan_id},
        }},
    }


def signed_stripe_post(client, event, secret=STRIPE_SECRET):
    body = json.dumps(event).encode()
    ts = str(int(time.time()))
    sig = hmac.new(secret.encode(), f"{ts}.".encode() + body,
                   hashlib.sha256).hexdigest()
    return client.post(
        "/api/v1/webhooks/stripe", content=body,
        headers={"stripe-signature": f"t={ts},v1={sig}",
                 "content-type": "application/json"},
    )


def current_plan(client):
    return client.get("/api/v1/billing/subscription").json()["plan_id"]


def test_catalogo_precos_aprovados_ativos(billing_client):
    data = billing_client.get("/api/v1/billing/plans").json()
    assert data["billing"]["prices_active"] is True
    assert data["billing"]["stripe_configured"] is True
    # MP aplicação própria Pandora Astra: 5 planos BRL ativos (2026-12-23).
    assert data["billing"]["mercadopago_configured"] is True
    assert "mercadopago_token_configured" not in data["billing"]
    assert "stripe_webhook_secret_configured" not in data["billing"]
    prices = {p["id"]: (p["price_brl_cents"], p["price_usd_cents"])
              for p in data["plans"]}
    assert prices == {
        "free": (0, 0),
        "starter": (1990, 490), "creator": (4990, 990), "pro": (9990, 1990),
        "ultra": (19990, 3990), "business": (49990, 9990),
    }
    # Cadastro novo nasce Free, cota limitada de teste.
    assert current_plan(billing_client) == "free"
    free = next(p for p in data["plans"] if p["id"] == "free")
    assert free["daily_ai_messages"] == 5 and free["max_projects"] == 1
    # /plans antigo (misc) também enxerga preço ativo.
    plans = billing_client.get("/api/v1/plans").json()
    assert plans["billing"]["prices_active"] is True
    assert all(p["price_brl_cents"] is not None for p in plans["plans"])


def test_checkout_stripe_link_publico_com_referencia(billing_client):
    resp = billing_client.post("/api/v1/billing/checkout/stripe",
                               json={"plan_id": "creator"})
    assert resp.status_code == 200, resp.text
    data = resp.json()
    assert data["checkout_url"].startswith("https://buy.stripe.com/")
    assert "client_reference_id=pandora_astra%3A1%3Acreator" in data["checkout_url"]
    assert data["currency"] == "USD" and data["price_usd_cents"] == 990


def test_checkout_mercadopago_link_publico_do_plano(billing_client):
    resp = billing_client.post("/api/v1/billing/checkout/mercadopago",
                               json={"plan_id": "creator"})
    assert resp.status_code == 200, resp.text
    data = resp.json()
    assert data["checkout_url"] == (
        "https://www.mercadopago.com.br/subscriptions/checkout"
        "?preapproval_plan_id=a1fe1190e87a46c4a2473ef910e01c53")
    assert data["currency"] == "BRL" and data["price_brl_cents"] == 4990


def test_webhook_assinado_e_dica_sem_entitlement(billing_client):
    # Sem chave própria configurada não há confirmação por API: registra,
    # mas NÃO muda o plano (webhook nunca marca pago sozinho).
    resp = signed_stripe_post(billing_client, stripe_event())
    assert resp.status_code == 200, resp.text
    assert resp.json() == {"received": True, "duplicate": False,
                           "confirmed": False}
    assert current_plan(billing_client) == "free"


def test_webhook_assinatura_invalida_recusada(billing_client):
    resp = signed_stripe_post(billing_client, stripe_event("evt_bad"),
                              secret="whsec_errado")
    assert resp.status_code == 400
    assert current_plan(billing_client) == "free"


def test_webhook_idempotente_e_entitlement_apos_confirmacao_api(
        billing_client, monkeypatch):
    session = stripe_event()["data"]["object"]

    async def fake_fetch(settings, path):
        assert path == "/v1/checkout/sessions/cs_test_123"
        return session

    monkeypatch.setattr(billing_service, "fetch_stripe_object", fake_fetch)
    # Chave própria simulada só para habilitar o caminho de confirmação.
    billing_client.app.state.settings = make_settings(
        billing_client.app.state.settings.data_dir.parent,
        stripe_secret_key="sk_test_simulada",
        stripe_webhook_secret=STRIPE_SECRET,
        billing_reconcile_token=RECONCILE_TOKEN,
    )
    resp = signed_stripe_post(billing_client, stripe_event())
    assert resp.status_code == 200 and resp.json()["confirmed"] is True
    assert current_plan(billing_client) == "pro"
    # Reentrega do mesmo evento: duplicado, nada muda.
    resp2 = signed_stripe_post(billing_client, stripe_event())
    assert resp2.json()["duplicate"] is True
    assert current_plan(billing_client) == "pro"
    subs = billing_client.get("/api/v1/billing/subscription").json()
    assert len(subs["subscriptions"]) == 1
    assert subs["subscriptions"][0]["status"] == "active"


def test_reconcile_exige_token_e_e_idempotente(billing_client):
    payload = {"provider": "stripe", "external_id": "sub_ext_1",
               "plan_id": "ultra", "status": "active",
               "email": "dono@exemplo.com"}
    # Sem token e sem ser OWNER? Primeiro usuário é OWNER: usa cliente novo
    # sem sessão para provar a recusa.
    with TestClient(billing_client.app) as anon:
        assert anon.post("/api/v1/billing/reconcile",
                         json=payload).status_code == 401
        bad = anon.post("/api/v1/billing/reconcile", json=payload,
                        headers={"x-billing-token": "errado"})
        assert bad.status_code == 401
        ok = anon.post("/api/v1/billing/reconcile", json=payload,
                       headers={"x-billing-token": RECONCILE_TOKEN})
        assert ok.status_code == 200 and ok.json()["applied"] is True
        again = anon.post("/api/v1/billing/reconcile", json=payload,
                          headers={"x-billing-token": RECONCILE_TOKEN})
        assert again.json()["applied"] is False
        assert again.json()["reason"] == "duplicate"
    assert current_plan(billing_client) == "ultra"
    # Cancelamento confirmado volta para o Free (só libera quando paga).
    cancel = {**payload, "status": "canceled"}
    resp = billing_client.post(
        "/api/v1/billing/reconcile", json=cancel,
        headers={"x-billing-token": RECONCILE_TOKEN})
    assert resp.json()["applied"] is True
    assert current_plan(billing_client) == "free"


def test_webhook_mercadopago_assinado_dica_e_invalido_recusado(billing_client):
    payload = {"id": 987654, "type": "subscription_preapproval",
               "data": {"id": "preapproval_test_1"}}
    body = json.dumps(payload).encode()
    ts = str(int(time.time()))
    manifest = f"id:preapproval_test_1;request-id:req-1;ts:{ts};"
    sig = hmac.new(MP_SECRET.encode(), manifest.encode(),
                   hashlib.sha256).hexdigest()
    resp = billing_client.post(
        "/api/v1/webhooks/mercadopago?data.id=preapproval_test_1",
        content=body,
        headers={"x-signature": f"ts={ts},v1={sig}", "x-request-id": "req-1",
                 "content-type": "application/json"})
    assert resp.status_code == 200, resp.text
    assert resp.json()["confirmed"] is False  # sem token próprio: só dica
    assert current_plan(billing_client) == "free"
    bad = billing_client.post(
        "/api/v1/webhooks/mercadopago?data.id=preapproval_test_1",
        content=body,
        headers={"x-signature": f"ts={ts},v1=deadbeef",
                 "x-request-id": "req-1", "content-type": "application/json"})
    assert bad.status_code == 400


def test_reconcile_state_exige_token(billing_client):
    with TestClient(billing_client.app) as anon:
        assert anon.get("/api/v1/billing/reconcile/state").status_code == 401
        ok = anon.get("/api/v1/billing/reconcile/state",
                      headers={"x-billing-token": RECONCILE_TOKEN})
        assert ok.status_code == 200
        data = ok.json()
        assert data["subscriptions"] == []
        assert data["pending_events"] == []


def test_webhook_mp_authorized_payment_busca_preapproval(billing_client, monkeypatch):
    """subscription_authorized_payment: data.id é pagamento, não assinatura."""
    calls = []

    async def fake_fetch(settings, path):
        calls.append(path)
        if path == "/authorized_payments/authpay_1":
            return {"id": "authpay_1", "preapproval_id": "pre_1",
                    "status": "processed"}
        if path == "/preapproval/pre_1":
            return {"id": "pre_1", "status": "authorized",
                    "external_reference": "pandora_astra:1:creator",
                    "payer_email": "dono@exemplo.com",
                    "next_payment_date": "2027-01-23T00:00:00.000-03:00"}
        return None

    monkeypatch.setattr(billing_service, "fetch_mercadopago_object", fake_fetch)
    payload = {"id": 555, "type": "subscription_authorized_payment",
               "data": {"id": "authpay_1"}}
    body = json.dumps(payload).encode()
    ts = str(int(time.time()))
    manifest = f"id:authpay_1;request-id:req-2;ts:{ts};"
    sig = hmac.new(MP_SECRET.encode(), manifest.encode(),
                   hashlib.sha256).hexdigest()
    resp = billing_client.post(
        "/api/v1/webhooks/mercadopago?data.id=authpay_1",
        content=body,
        headers={"x-signature": f"ts={ts},v1={sig}", "x-request-id": "req-2",
                 "content-type": "application/json"})
    assert resp.status_code == 200, resp.text
    assert resp.json()["confirmed"] is True
    assert calls == ["/authorized_payments/authpay_1", "/preapproval/pre_1"]
    assert current_plan(billing_client) == "creator"


def test_webhook_secret_bootstrap_uma_vez_e_assinatura(tmp_path, monkeypatch):
    """Chave do webhook MP chega via bearer (cofre), grava no .env, trava.

    Depois de gravada: assinatura inválida = 400, válida = dica aceita,
    e entitlement continua só após confirmação por API (plano segue Free).
    """
    env_file = tmp_path / ".env"
    monkeypatch.setenv("PANDORA_ENV_FILE", str(env_file))
    settings = make_settings(tmp_path, billing_reconcile_token=RECONCILE_TOKEN)
    with TestClient(create_app(settings)) as c:
        register(c)
        secret = "chave-teste-webhook-1234567890"
        resp = c.post("/api/v1/admin/webhook-secret/mercadopago",
                      json={}, headers={"authorization": f"Bearer {secret}"})
        assert resp.status_code == 200, resp.text
        assert secret not in resp.text
        assert f"MERCADOPAGO_WEBHOOK_SECRET={secret}" in env_file.read_text()
        # Sem sessão OWNER e sem token interno: recusada sempre (C1).
        with TestClient(c.app) as anon:
            again = anon.post("/api/v1/admin/webhook-secret/mercadopago",
                              json={"secret": "outra-chave-1234567890abcd"})
            assert again.status_code == 401
        # Assinatura inválida agora é recusada com 400.
        payload = {"id": 111, "type": "subscription_preapproval",
                   "data": {"id": "preapproval_x"}}
        body = json.dumps(payload).encode()
        ts = str(int(time.time()))
        bad = c.post("/api/v1/webhooks/mercadopago?data.id=preapproval_x",
                     content=body,
                     headers={"x-signature": f"ts={ts},v1=deadbeef",
                              "x-request-id": "req-9",
                              "content-type": "application/json"})
        assert bad.status_code == 400
        # Assinatura válida: dica aceita, mas NÃO libera plano pago.
        manifest = f"id:preapproval_x;request-id:req-9;ts:{ts};"
        sig = hmac.new(secret.encode(), manifest.encode(),
                       hashlib.sha256).hexdigest()
        ok = c.post("/api/v1/webhooks/mercadopago?data.id=preapproval_x",
                    content=body,
                    headers={"x-signature": f"ts={ts},v1={sig}",
                             "x-request-id": "req-9",
                             "content-type": "application/json"})
        assert ok.status_code == 200 and ok.json()["confirmed"] is False
        assert current_plan(c) == "free"
