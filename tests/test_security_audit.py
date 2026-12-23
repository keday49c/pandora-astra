"""Regressões da auditoria total 2026-12-23."""
import time

from fastapi.testclient import TestClient

from app.main import create_app
from app.services import billing as billing_service
from tests.conftest import make_settings, register


def test_headers_e_docs_fechados(client):
    resp = client.get("/")
    assert resp.headers["x-content-type-options"] == "nosniff"
    assert resp.headers["x-frame-options"] == "DENY"
    assert "frame-ancestors 'none'" in resp.headers["content-security-policy"]
    assert client.get("/docs").status_code == 404
    assert client.get("/openapi.json").status_code == 404
    assert "storage_free_bytes" not in client.get("/health/ready").text


def test_csrf_origin_cruzada_bloqueada(owner):
    resp = owner.post("/api/v1/auth/logout",
                      headers={"Origin": "https://evil.example"})
    assert resp.status_code == 403


def test_login_rate_limit(client):
    register(client)
    codes = []
    for _ in range(12):
        codes.append(client.post("/api/v1/auth/login", json={
            "email": "dono@exemplo.com", "password": "errada-123"}).status_code)
    assert 429 in codes


def test_webhook_sem_segredo_recusa_e_invalido_nao_envenena(tmp_path):
    settings = make_settings(tmp_path)
    with TestClient(create_app(settings)) as c:
        register(c)
        assert c.post("/api/v1/webhooks/stripe", json={
            "id": "evt_x", "type": "checkout.session.completed"}).status_code == 503
        assert c.post("/api/v1/webhooks/mercadopago", json={
            "id": 1, "type": "subscription_preapproval",
            "data": {"id": "pre_1"}}).status_code == 503


def test_bootstrap_segredo_sem_auth_recusado(tmp_path):
    settings = make_settings(tmp_path)
    with TestClient(create_app(settings)) as c:
        resp = c.post("/api/v1/admin/webhook-secret/mercadopago",
                      json={"secret": "chave-atacante-1234567890"})
        assert resp.status_code == 401


def test_mp_assinatura_velha_recusada():
    import hashlib, hmac
    secret = "segredo-teste-1234567890"
    ts = str(int(time.time()) - 86400)
    manifest = f"id:pre_1;request-id:req;ts:{ts};"
    sig = hmac.new(secret.encode(), manifest.encode(), hashlib.sha256).hexdigest()
    assert billing_service.verify_mercadopago_signature(
        secret, f"ts={ts},v1={sig}", "req", "pre_1") is False


def test_free_nao_usa_modo_ultra(client):
    register(client)
    with TestClient(client.app) as free:
        register(free, email="free@exemplo.com", name="Free")
        conv = free.post("/api/v1/conversations", json={"title": "t"})
        cid = conv.json()["conversation"]["id"]
        resp = free.post(f"/api/v1/chat/conversations/{cid}/stream",
                         json={"content": "oi", "mode": "ultra"})
        assert resp.status_code == 429
