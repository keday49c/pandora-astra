"""OWNER com benefícios Business (sem cobrança/assinatura falsa) e
login com Google preparado (estado honesto sem credencial)."""
from tests.conftest import make_settings, register
from fastapi.testclient import TestClient
from app.main import create_app


def test_owner_effective_business_sem_assinatura_falsa(client):
    resp = register(client)  # primeiro = OWNER
    user = resp.json()["user"]
    assert user["role"] == "OWNER"
    assert user["plan_id"] == "business"
    assert user["stored_plan_id"] == "free"
    assert user["entitlement"] == "owner_business"
    me = client.get("/api/v1/auth/me").json()["user"]
    assert me["plan_id"] == "business"
    plans = client.get("/api/v1/plans").json()["plans"]
    current = [p["id"] for p in plans if p["is_current"]]
    assert current == ["business"]
    business = [p for p in plans if p["id"] == "business"][0]
    assert business["daily_ai_messages"] == 3000
    assert business["max_projects"] == 1000
    # nenhuma assinatura paga falsa criada
    admin = client.get("/api/v1/admin/users").json()
    owner_row = [u for u in admin["users"] if u["role"] == "OWNER"][0]
    assert owner_row["effective_plan_id"] == "business"
    assert owner_row["ai_daily_limit"] == 3000
    assert owner_row["subscriptions"] == []


def test_usuario_comum_continua_free(client):
    register(client)
    client.post("/api/v1/auth/logout")
    resp = register(client, email="comum@exemplo.com", name="Comum")
    user = resp.json()["user"]
    assert user["role"] == "USER"
    assert user["plan_id"] == "free"
    assert user["entitlement"] == "plan"


def test_google_status_e_start_sem_credencial(tmp_path):
    with TestClient(create_app(make_settings(tmp_path)),
                    headers={"X-Requested-With": "PandoraAstra"},
                    follow_redirects=False) as c:
        status = c.get("/api/v1/auth/google/status").json()
        assert status["configured"] is False
        assert status["redirect_uri"].endswith(
            "/api/v1/auth/google/callback")
        start = c.get("/api/v1/auth/google/start")
        assert start.status_code == 302
        assert "google=indisponivel" in start.headers["location"]


def test_google_start_com_credencial_redireciona(tmp_path):
    settings = make_settings(
        tmp_path, google_oauth_client_id="cliente-teste",
        google_oauth_client_secret="segredo-teste")
    with TestClient(create_app(settings),
                    headers={"X-Requested-With": "PandoraAstra"},
                    follow_redirects=False) as c:
        assert c.get("/api/v1/auth/google/status").json()["configured"]
        start = c.get("/api/v1/auth/google/start")
        assert start.status_code == 302
        loc = start.headers["location"]
        assert loc.startswith("https://accounts.google.com/")
        assert "code_challenge_method=S256" in loc
        assert "segredo-teste" not in loc
        # callback com state inválido não cria sessão
        bad = c.get("/api/v1/auth/google/callback?code=x&state=y")
        assert "google=estado-invalido" in bad.headers["location"]
