"""Suporte, termos/privacidade, reclamações e painel admin (OWNER)."""
from fastapi.testclient import TestClient

from tests.conftest import register


def _second_user(client):
    other = TestClient(client.app)
    register(other, "cliente@exemplo.com", "Cliente")
    return other


def test_termos_privacidade_e_suporte_visiveis(client):
    for path in ("/termos", "/privacidade"):
        resp = client.get(path)
        assert resp.status_code == 200
        assert "usaesuporte@gmail.com" in resp.text
        assert "suporteusae@gmail.com" not in resp.text
    index = client.get("/").text
    assert "usaesuporte@gmail.com" in index
    assert "Reclamações e Sugestões" in index
    assert 'id="register-accept-terms"' in index
    js = client.get("/app.js").text
    for trecho in ("Termos de Uso", "Política de Privacidade", "art. 49",
                   "LGPD", "Painel Admin", "Reclamações e Sugestões"):
        assert trecho in js


def test_cadastro_exige_aceite_dos_termos(client):
    resp = client.post("/api/v1/auth/register", json={
        "name": "Sem Aceite", "email": "sem@exemplo.com",
        "password": "senha-forte-1"})
    assert resp.status_code == 422
    ok = register(client)
    assert ok.json()["user"]["terms_accepted_at"]


def test_admin_somente_owner_e_fluxo_completo(client):
    register(client)  # OWNER
    other = _second_user(client)
    assert other.get("/api/v1/admin/overview").status_code == 403
    assert other.get("/api/v1/admin/users").status_code == 403

    overview = client.get("/api/v1/admin/overview")
    assert overview.status_code == 200, overview.text
    assert overview.json()["counts"]["users"] == 2
    assert overview.json()["support_email"] == "usaesuporte@gmail.com"

    users = client.get("/api/v1/admin/users?q=cliente").json()["users"]
    assert len(users) == 1 and users[0]["plan_id"] == "free"
    uid = users[0]["id"]

    # Troca manual registrada + bloqueio encerra acesso.
    resp = client.patch(f"/api/v1/admin/users/{uid}",
                        json={"plan_id": "creator", "reason": "teste"})
    assert resp.status_code == 200 and resp.json()["user"]["plan_id"] == "creator"
    assert client.patch(f"/api/v1/admin/users/{uid}",
                        json={"blocked": True, "reason": "abuso"}).status_code == 200
    assert other.get("/api/v1/auth/me").status_code in (401, 403)  # sessões encerradas
    assert client.patch(f"/api/v1/admin/users/{uid}",
                        json={"blocked": False}).status_code == 200

    link = client.post(f"/api/v1/admin/users/{uid}/reset-link")
    assert link.status_code == 200 and "token=" in link.json()["reset_url"]

    for path in ("/api/v1/admin/billing", "/api/v1/admin/usage",
                 "/api/v1/admin/operations", "/api/v1/admin/system",
                 "/api/v1/admin/settings"):
        assert client.get(path).status_code == 200, path

    # Preço/cota editáveis valem no backend e persistem no catálogo.
    resp = client.patch("/api/v1/admin/settings/plans/creator", json={
        "daily_ai_messages": 123, "price_brl_cents": 5990})
    assert resp.status_code == 200
    plans = client.get("/api/v1/billing/plans").json()["plans"]
    creator = [p for p in plans if p["id"] == "creator"][0]
    assert creator["daily_ai_messages"] == 123
    assert creator["price_brl_cents"] == 5990

    assert other.post("/api/v1/auth/login", json={
        "email": "cliente@exemplo.com", "password": "senha-forte-1"}).status_code == 200
    # Manutenção bloqueia usuário comum, não o OWNER nem páginas legais.
    assert client.patch("/api/v1/admin/settings/maintenance",
                        json={"enabled": True, "message": "Manutenção teste"}
                        ).status_code == 200
    assert other.get("/api/v1/plans").status_code == 503
    assert client.get("/api/v1/plans").status_code == 200
    assert other.get("/termos").status_code == 200
    assert client.patch("/api/v1/admin/settings/maintenance",
                        json={"enabled": False}).status_code == 200
    assert other.get("/api/v1/plans").status_code == 200


def test_reclamacao_visitante_aparece_no_admin_e_responde(client):
    register(client)  # OWNER
    visitor = TestClient(client.app)
    resp = visitor.post("/api/v1/admin/support/messages", json={
        "kind": "reclamacao", "subject": "Não consegui assinar",
        "message": "O checkout voltou para a tela de planos.",
        "contact_email": "visitante@exemplo.com", "contact_name": "Visitante"})
    assert resp.status_code == 201, resp.text
    protocol = resp.json()["protocol"]
    assert protocol.startswith("ASTRA-")

    inbox = client.get("/api/v1/admin/support/messages?status=new").json()["messages"]
    assert len(inbox) == 1
    assert inbox[0]["protocol"] == protocol
    assert inbox[0]["email_notification_status"] in (
        "pending", "sent", "not_configured", "failed")

    resp = client.patch(f"/api/v1/admin/support/messages/{inbox[0]['id']}", json={
        "status": "answered", "admin_reply": "Corrigido, tente novamente."})
    assert resp.status_code == 200
    assert resp.json()["message"]["status"] == "answered"

    # Honeypot descarta robô sem gravar.
    resp = visitor.post("/api/v1/admin/support/messages", json={
        "kind": "sugestao", "subject": "spam", "message": "spam spam",
        "contact_email": "bot@exemplo.com", "website": "http://spam"})
    assert resp.status_code == 201
    assert len(client.get("/api/v1/admin/support/messages").json()["messages"]) == 1
