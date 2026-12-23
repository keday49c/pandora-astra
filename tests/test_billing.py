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
    # MP ainda sem aplicação própria: honesto, não configurado.
    assert data["billing"]["mercadopago_configured"] is False
    prices = {p["id"]: (p["price_brl_cents"], p["price_usd_cents"])
              for p in data["plans"]}
    assert prices == {
        "starter": (1990, 490), "creator": (4990, 990), "pro": (9990, 1990),
        "ultra": (19990, 3990), "business": (49990, 9990),
    }
    # /plans antigo (misc) também enxerga preço ativo.
    plans = billing_client.get("/api/v1/plans").json()
    assert plans["billing"]["prices_active"] is True
    assert all(p["price_brl_cents"] for p in plans["plans"])


def test_checkout_stripe_link_publico_com_referencia(billing_client):
    resp = billing_client.post("/api/v1/billing/checkout/stripe",
                               json={"plan_id": "creator"})
    assert resp.status_code == 200, resp.text
    data = resp.json()
    assert data["checkout_url"].startswith("https://buy.stripe.com/")
    assert "client_reference_id=pandora_astra%3A1%3Acreator" in data["checkout_url"]
    assert data["currency"] == "USD" and data["price_usd_cents"] == 990


def test_checkout_mercadopago_503_honesto_sem_aplicacao(billing_client):
    resp = billing_client.post("/api/v1/billing/checkout/mercadopago",
                               json={"plan_id": "creator"})
    assert resp.status_code == 503
    assert "Mercado Pago" in resp.json()["error"]["message"]


def test_webhook_assinado_e_dica_sem_entitlement(billing_client):
    # Sem chave própria configurada não há confirmação por API: registra,
    # mas NÃO muda o plano (webhook nunca marca pago sozinho).
    resp = signed_stripe_post(billing_client, stripe_event())
    assert resp.status_code == 200, resp.text
    assert resp.json() == {"received": True, "duplicate": False,
                           "confirmed": False}
    assert current_plan(billing_client) == "starter"


def test_webhook_assinatura_invalida_recusada(billing_client):
    resp = signed_stripe_post(billing_client, stripe_event("evt_bad"),
                              secret="whsec_errado")
    assert resp.status_code == 400
    assert current_plan(billing_client) == "starter"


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
    # Cancelamento confirmado volta para starter.
    cancel = {**payload, "status": "canceled"}
    resp = billing_client.post(
        "/api/v1/billing/reconcile", json=cancel,
        headers={"x-billing-token": RECONCILE_TOKEN})
    assert resp.json()["applied"] is True
    assert current_plan(billing_client) == "starter"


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
    assert current_plan(billing_client) == "starter"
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
