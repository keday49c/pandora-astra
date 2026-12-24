"""Testes da fatia vertical v0.1+v0.2 (fluxo da seção 83, sem provedor real)."""
import io
import zipfile

from fastapi.testclient import TestClient

from app.main import create_app
from tests.conftest import make_settings, register


def test_health(client):
    assert client.get("/health/live").json()["status"] == "ok"
    ready = client.get("/health/ready")
    assert ready.status_code == 200
    assert ready.json()["checks"]["database"] is True
    assert ready.json()["checks"]["storage"] is True


def test_primeiro_cadastro_e_owner_com_workspace(client):
    resp = register(client)
    body = resp.json()
    assert body["user"]["role"] == "OWNER"
    assert body["workspace_id"] >= 1
    assert "pandora_session" in resp.cookies
    me = client.get("/api/v1/auth/me").json()
    assert me["user"]["email"] == "dono@exemplo.com"
    assert me["workspace"]["name"]


def test_login_logout_e_senha_errada(client):
    register(client)
    client.post("/api/v1/auth/logout")
    assert client.get("/api/v1/auth/me").status_code == 401
    bad = client.post("/api/v1/auth/login",
                      json={"email": "dono@exemplo.com", "password": "errada-123"})
    assert bad.status_code == 401
    ok = client.post("/api/v1/auth/login",
                     json={"email": "dono@exemplo.com", "password": "senha-forte-1"})
    assert ok.status_code == 200
    assert client.get("/api/v1/auth/me").status_code == 200


def test_isolamento_entre_usuarios(tmp_path):
    app = create_app(make_settings(tmp_path))
    with TestClient(app) as a, TestClient(app) as b:
        register(a, "a@exemplo.com", "Usuária A")
        register(b, "b@exemplo.com", "Usuário B")
        assert b.get("/api/v1/auth/me").json()["user"]["role"] == "USER"
        proj = a.post("/api/v1/projects", json={"name": "Projeto da A"}).json()["project"]
        conv = a.post("/api/v1/conversations", json={"title": "Conversa da A"}).json()["conversation"]
        # B não enxerga nada da A
        assert b.get("/api/v1/projects").json()["projects"] == []
        assert b.get("/api/v1/conversations").json()["conversations"] == []
        assert b.get(f"/api/v1/projects/{proj['id']}").status_code == 404
        assert b.get(f"/api/v1/conversations/{conv['id']}").status_code == 404
        assert b.delete(f"/api/v1/projects/{proj['id']}").status_code == 404
        assert b.get(f"/api/v1/projects/{proj['id']}/download.zip").status_code == 404


def test_projeto_arquivo_editor_e_zip(owner):
    proj = owner.post("/api/v1/projects", json={"name": "Meu Site"}).json()["project"]
    pid = proj["id"]
    owner.put(f"/api/v1/projects/{pid}/files",
              json={"path": "index.html", "content": "<h1>Olá</h1>"})
    owner.put(f"/api/v1/projects/{pid}/files",
              json={"path": "notas.md", "content": "# Notas"})
    detail = owner.get(f"/api/v1/projects/{pid}").json()
    assert detail["project"]["file_count"] == 2
    file_id = detail["files"][0]["id"]
    content = owner.get(f"/api/v1/projects/{pid}/files/{file_id}").json()["file"]
    assert content["content"]
    # Edição salva de verdade
    owner.put(f"/api/v1/projects/{pid}/files",
              json={"path": "index.html", "content": "<h1>Editado</h1>"})
    zip_resp = owner.get(f"/api/v1/projects/{pid}/download.zip")
    assert zip_resp.status_code == 200
    with zipfile.ZipFile(io.BytesIO(zip_resp.content)) as archive:
        assert sorted(archive.namelist()) == ["index.html", "notas.md"]
        assert archive.read("index.html").decode() == "<h1>Editado</h1>"
    # Job de exportação registrado
    jobs = owner.get("/api/v1/jobs").json()["jobs"]
    assert any(j["kind"] == "project_export_zip" and j["status"] == "completed"
               for j in jobs)
    # Path traversal recusado
    assert owner.put(f"/api/v1/projects/{pid}/files",
                     json={"path": "../fora.txt", "content": "x"}).status_code == 422


def test_upload_e_limite(owner):
    proj = owner.post("/api/v1/projects", json={"name": "Uploads"}).json()["project"]
    pid = proj["id"]
    resp = owner.post(f"/api/v1/projects/{pid}/upload",
                      files={"file": ("dados.txt", b"conteudo real", "text/plain")})
    assert resp.status_code == 201
    assert resp.json()["file"]["size_bytes"] == len(b"conteudo real")
    # Duplicado recusado
    dup = owner.post(f"/api/v1/projects/{pid}/upload",
                     files={"file": ("dados.txt", b"outro", "text/plain")})
    assert dup.status_code == 409
    # ZIP inclui o arquivo enviado
    zip_resp = owner.get(f"/api/v1/projects/{pid}/download.zip")
    with zipfile.ZipFile(io.BytesIO(zip_resp.content)) as archive:
        assert archive.read("dados.txt") == b"conteudo real"


def test_upload_acima_do_limite(tmp_path):
    settings = make_settings(tmp_path, max_upload_bytes=10)
    with TestClient(create_app(settings)) as c:
        register(c)
        pid = c.post("/api/v1/projects", json={"name": "P"}).json()["project"]["id"]
        resp = c.post(f"/api/v1/projects/{pid}/upload",
                      files={"file": ("grande.bin", b"x" * 100, "application/octet-stream")})
        assert resp.status_code == 413


def test_conversa_persistente_apos_relogar(owner):
    conv = owner.post("/api/v1/conversations", json={"title": "Nova conversa"}).json()["conversation"]
    # IA não configurada: 503 honesto, mensagem do usuário salva, sem resposta simulada
    resp = owner.post(f"/api/v1/chat/conversations/{conv['id']}/stream",
                      json={"content": "Crie um site simples"})
    assert resp.status_code == 503
    assert "não configurada" in resp.json()["error"]["message"]
    owner.post("/api/v1/auth/logout")
    owner.post("/api/v1/auth/login",
               json={"email": "dono@exemplo.com", "password": "senha-forte-1"})
    detail = owner.get(f"/api/v1/conversations/{conv['id']}").json()
    assert detail["conversation"]["title"].startswith("Crie um site")
    assert [m["role"] for m in detail["messages"]] == ["user"]
    jobs = owner.get("/api/v1/jobs").json()["jobs"]
    assert any(j["kind"] == "ai_chat" and j["status"] == "failed" for j in jobs)


def test_provider_status_not_configured(owner):
    status = owner.get("/api/v1/providers/status").json()
    assert status["status"] == "not_configured"
    assert status["deployment"] is None
    assert status["auth_mode"] is None
    # Nenhum valor de segredo vaza: só flags booleanas *_configured.
    for key, value in status["billing"].items():
        if key.endswith("_configured"):
            assert isinstance(value, bool), key


def test_planos_sem_preco_e_billing_desabilitado(owner):
    data = owner.get("/api/v1/plans").json()
    assert [p["id"] for p in data["plans"]] == [
        "free", "starter", "creator", "pro", "ultra", "business"]
    # Preços aprovados pelo David em 2026-12-23 13:27 -03; Free = R$0.
    assert [p["price_brl_cents"] for p in data["plans"]] == [
        0, 1990, 4990, 9990, 19990, 49990]
    # OWNER tem entitlement Business sem cobrança (2026-12-24); usuário
    # comum que não pagou continua Free (test_owner_google).
    assert [p["id"] for p in data["plans"] if p["is_current"]] == ["business"]
    assert data["billing"]["prices_active"] is True
    checkout = owner.post("/api/v1/billing/checkout",
                          json={"plan_id": "creator", "provider": "mercadopago"})
    assert checkout.status_code == 200, checkout.text
    assert "mercadopago.com.br/subscriptions/checkout" in checkout.json()["checkout_url"]


def test_cota_diaria_bloqueia_com_429(tmp_path):
    settings = make_settings(tmp_path, daily_ai_override=0)
    with TestClient(create_app(settings)) as c:
        register(c)
        conv = c.post("/api/v1/conversations", json={}).json()["conversation"]
        resp = c.post(f"/api/v1/chat/conversations/{conv['id']}/stream",
                      json={"content": "Olá"})
        assert resp.status_code == 429
        assert "Cota diária" in resp.json()["error"]["message"]
        usage = c.get("/api/v1/usage").json()
        assert usage["ai_daily_limit"] == 0
        assert usage["ai_messages_today"] == 0


def test_chat_streaming_ledger_e_cota(tmp_path, monkeypatch):
    """Provedor substituído SOMENTE no teste (dublê), para validar SSE+ledger+cota."""
    from app.services import ai as ai_service

    async def fake_stream(settings, history, *, mode="balanced", on_usage=None):
        for delta in ["Olá", ", ", "mundo!"]:
            yield delta
        if on_usage is not None:
            on_usage(None)  # dublê sem usage: ledger deve registrar null

    monkeypatch.setattr(ai_service, "stream_chat", fake_stream)
    settings = make_settings(
        tmp_path, daily_ai_override=1,
        azure_endpoint="https://exemplo.openai.azure.com",
        azure_deployment="deployment-teste", azure_api_key="chave-de-teste",
    )
    with TestClient(create_app(settings)) as c:
        register(c)
        assert c.get("/api/v1/providers/status").json()["status"] == "configured"
        conv = c.post("/api/v1/conversations", json={}).json()["conversation"]
        resp = c.post(f"/api/v1/chat/conversations/{conv['id']}/stream",
                      json={"content": "Diga olá"})
        assert resp.status_code == 200
        assert "response.delta" in resp.text
        assert "response.completed" in resp.text
        detail = c.get(f"/api/v1/conversations/{conv['id']}").json()
        assert detail["messages"][-1] == {
            **detail["messages"][-1], "role": "assistant", "content": "Olá, mundo!"}
        usage = c.get("/api/v1/usage").json()
        assert usage["ai_messages_today"] == 1
        kinds = [entry["kind"] for entry in usage["ledger"]]
        assert "ai_message" in kinds and "ai_usage" in kinds
        # Dublê não emitiu usage: registrado como null, nunca inventado
        assert usage["tokens"]["total_tokens"] == 0
        assert usage["tokens"]["responses_without_usage"] == 1
        # Segunda mensagem estoura a cota de 1/dia
        resp2 = c.post(f"/api/v1/chat/conversations/{conv['id']}/stream",
                       json={"content": "De novo"})
        assert resp2.status_code == 429
        jobs = c.get("/api/v1/jobs").json()["jobs"]
        assert any(j["kind"] == "ai_chat" and j["status"] == "completed" for j in jobs)


def test_limite_de_projetos_do_plano(owner):
    # Usuário comum Free: 1 projeto só (OWNER tem Business, 2026-12-24).
    owner.post("/api/v1/auth/logout")
    register(owner, email="comum@exemplo.com", name="Comum")
    assert owner.post("/api/v1/projects",
                      json={"name": "P0"}).status_code == 201
    resp = owner.post("/api/v1/projects", json={"name": "Segundo"})
    assert resp.status_code == 429


def test_frontend_e_openapi_desligado(client):
    index = client.get("/")
    assert index.status_code == 200
    assert "Pandora" in index.text
    assert client.get("/styles.css").status_code == 200
    assert client.get("/app.js").status_code == 200
    assert client.get("/assets/logo.svg").status_code == 200
    # Auditoria v0.5.1: OpenAPI/docs desligados em produção (superfície
    # menor); rotas da API seguem respondendo normalmente.
    assert client.get("/openapi.json").status_code == 404
    assert client.get("/docs").status_code == 404
    assert client.get("/manifest.webmanifest").status_code == 200
    assert client.get("/sw.js").status_code == 200
    assert client.get("/offline.html").status_code == 200
