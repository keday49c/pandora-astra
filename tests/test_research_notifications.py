"""Pesquisa documental + notificações + PWA (seções 21, 60, 65).

Os routers são incluídos aqui se o main ainda não os incluir (frentes
paralelas): depois da integração no main, o include vira no-op.
"""
import json
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from app.main import create_app
from app.routers import notifications as notifications_router
from app.routers import research as research_router
from app.services import notifications as notif_svc
from tests.conftest import make_settings, register

FRONTEND = Path(__file__).resolve().parent.parent / "frontend"


def build_client(tmp_path, **overrides):
    overrides.setdefault("daily_ai_override", 100)
    app = create_app(make_settings(tmp_path, **overrides))
    paths = {getattr(r, "path", "") for r in app.routes}
    if "/api/v1/research/status" not in paths:
        app.include_router(research_router.router)
    if "/api/v1/notifications" not in paths:
        app.include_router(notifications_router.router)
    return TestClient(app)


@pytest.fixture()
def client(tmp_path):
    with build_client(tmp_path) as c:
        register(c)
        yield c


def seed(client):
    project = client.post("/api/v1/projects", json={
        "name": "Loja de bolos",
        "description": "Catálogo de bolos artesanais para encomenda"}).json()
    pid = project["project"]["id"]
    client.put(f"/api/v1/projects/{pid}/files", json={
        "path": "cardapio.md",
        "content": "Bolo de cenoura com chocolate. Bolo de cenoura é o "
                   "mais pedido. Também temos torta de limão."})
    artifact = client.post("/api/v1/artifacts", json={
        "name": "Plano de marketing",
        "content": "Divulgar o bolo de cenoura no Instagram toda semana."}
    ).json()["artifact"]
    memory = client.post("/api/v1/memories", json={
        "content": "O cliente prefere bolo de cenoura sem açúcar."}
    ).json()["memory"]
    return pid, artifact["id"], memory["id"]


# --- Pesquisa documental ---

def test_search_finds_snippets_with_citations(client):
    seed(client)
    resp = client.post("/api/v1/research/search",
                       json={"query": "bolo cenoura"})
    assert resp.status_code == 200, resp.text
    data = resp.json()
    assert data["mode"] == "documental"
    assert data["total_matches"] >= 3
    types = {r["source"]["source_type"] for r in data["results"]}
    assert {"project_file", "artifact", "memory"} <= types
    top = data["results"][0]
    assert top["snippets"] and "cenoura" in top["snippets"][0].lower()
    assert top["source"]["label"] and top["source"]["source_id"]


def test_search_accent_insensitive_and_source_filter(client):
    seed(client)
    resp = client.post("/api/v1/research/search", json={
        "query": "catalogo", "sources": ["projects"]})
    assert resp.status_code == 200
    assert resp.json()["total_matches"] == 1
    resp = client.post("/api/v1/research/search", json={
        "query": "cenoura", "sources": ["memories"]})
    results = resp.json()["results"]
    assert results and all(
        r["source"]["source_type"] == "memory" for r in results)


def test_search_isolated_per_user(client, tmp_path):
    seed(client)
    with build_client(tmp_path / "outro") as other:
        register(other, email="outra@exemplo.com", name="Outra")
        resp = other.post("/api/v1/research/search",
                          json={"query": "cenoura"})
        assert resp.json()["total_matches"] == 0


def test_search_requires_auth(tmp_path):
    with build_client(tmp_path) as anon:
        assert anon.post("/api/v1/research/search",
                         json={"query": "bolo"}).status_code == 401


def test_compare_documents(client):
    _, artifact_id, memory_id = seed(client)
    resp = client.post("/api/v1/research/compare", json={
        "a_type": "artifact", "a_id": artifact_id,
        "b_type": "memory", "b_id": memory_id})
    assert resp.status_code == 200, resp.text
    data = resp.json()
    assert 0 < data["similarity_jaccard"] < 1
    common = {t["term"] for t in data["common_terms"]}
    assert {"bolo", "cenoura"} <= common
    assert data["a"]["title"] == "Plano de marketing"


def test_compare_foreign_document_404(client):
    seed(client)
    resp = client.post("/api/v1/research/compare", json={
        "a_type": "artifact", "a_id": 99999,
        "b_type": "memory", "b_id": 99999})
    assert resp.status_code == 404


def test_report_saved_as_artifact(client):
    seed(client)
    resp = client.post("/api/v1/research/report",
                       json={"query": "bolo de cenoura"})
    assert resp.status_code == 201, resp.text
    data = resp.json()
    assert data["artifact"]["id"]
    assert "Fonte:" in data["markdown"] and "cenoura" in data["markdown"]
    saved = client.get(f"/api/v1/artifacts/{data['artifact']['id']}").json()
    assert saved["artifact"]["content"] == data["markdown"]


def test_report_no_matches_is_honest(client):
    seed(client)
    resp = client.post("/api/v1/research/report",
                       json={"query": "submarino amarelo"})
    assert resp.json()["total_matches"] == 0
    assert "Nenhum documento" in resp.json()["markdown"]


def test_research_quota_enforced(tmp_path):
    with build_client(tmp_path, daily_ai_override=2) as c:
        register(c)
        for _ in range(2):
            assert c.post("/api/v1/research/search",
                          json={"query": "bolo"}).status_code == 200
        assert c.post("/api/v1/research/search",
                      json={"query": "bolo"}).status_code == 429
        status = c.get("/api/v1/research/status").json()
        assert status["quota"] == {"used_today": 2, "daily_limit": 2}


def test_web_search_honest_without_provider(client, monkeypatch):
    monkeypatch.delenv("PANDORA_WEB_SEARCH_PROVIDER", raising=False)
    monkeypatch.delenv("PANDORA_WEB_SEARCH_API_KEY", raising=False)
    status = client.get("/api/v1/research/status").json()
    assert status["documental"]["available"] is True
    assert status["web"]["configured"] is False
    resp = client.post("/api/v1/research/web-search",
                       json={"query": "bolo"})
    assert resp.status_code == 503
    assert "documental" in resp.json()["error"]["message"]


# --- Notificações ---

def test_notification_crud_flow(client):
    created = client.post("/api/v1/notifications", json={
        "title": "Lembrete", "body": "Revisar o cardápio"}).json()
    nid = created["notification"]["id"]
    assert client.get("/api/v1/notifications/unread-count").json() == {
        "unread_count": 1}
    read = client.post(f"/api/v1/notifications/{nid}/read").json()
    assert read["notification"]["read"] is True
    assert read["unread_count"] == 0
    archived = client.post(f"/api/v1/notifications/{nid}/archive").json()
    assert archived["notification"]["archived"] is True
    active = client.get("/api/v1/notifications").json()["notifications"]
    assert all(n["id"] != nid for n in active)
    archived_list = client.get(
        "/api/v1/notifications", params={"status": "archived"}
    ).json()["notifications"]
    assert any(n["id"] == nid for n in archived_list)
    assert client.delete(f"/api/v1/notifications/{nid}").status_code == 200
    assert client.delete(f"/api/v1/notifications/{nid}").status_code == 404


def test_notification_read_all(client):
    for i in range(3):
        client.post("/api/v1/notifications", json={"title": f"Aviso {i}"})
    resp = client.post("/api/v1/notifications/read-all").json()
    assert resp["marked_read"] == 3 and resp["unread_count"] == 0


def test_notification_preferences_skip_category(client):
    prefs = client.put("/api/v1/notifications/preferences",
                       json={"jobs": False}).json()["preferences"]
    assert prefs == {"jobs": False, "subscription": True, "system": True}
    created = client.post("/api/v1/notifications", json={
        "type": "job_completed", "title": "Job pronto"}).json()
    assert created["skipped"] is True and created["notification"] is None
    ok = client.post("/api/v1/notifications", json={
        "type": "subscription", "title": "Plano ativo"}).json()
    assert ok["skipped"] is False


def test_notification_events_dedupe_and_isolation(client, tmp_path):
    me = client.get("/api/v1/auth/me").json()["user"]["id"]
    first = notif_svc.notify_job_finished(me, 42, "builder", "completed")
    again = notif_svc.notify_job_finished(me, 42, "builder", "completed")
    assert first["id"] == again["id"]  # retry não duplica
    failed = notif_svc.notify_job_finished(me, 43, "builder", "failed",
                                           "sem cota")
    assert failed["type"] == "job_failed"
    sub = notif_svc.notify_subscription(me, "Pandora Creator", "active",
                                        dedupe_key="sub:1:active")
    assert sub["type"] == "subscription" and sub["link"] == "/planos"
    assert client.get("/api/v1/notifications/unread-count").json()[
        "unread_count"] == 3
    with build_client(tmp_path / "outro") as other:
        register(other, email="outra@exemplo.com", name="Outra")
        assert other.get("/api/v1/notifications").json()[
            "notifications"] == []
        # id de outro usuário não é acessível
        assert other.post(
            f"/api/v1/notifications/{first['id']}/read").status_code == 404


def test_notification_invalid_type_and_status(client):
    assert client.post("/api/v1/notifications", json={
        "type": "spam", "title": "x"}).status_code == 422
    assert client.get("/api/v1/notifications",
                      params={"status": "spam"}).status_code == 422


# --- PWA ---

def test_pwa_manifest_valid():
    manifest = json.loads(
        (FRONTEND / "manifest.webmanifest").read_text(encoding="utf-8"))
    assert manifest["name"] == "Pandora Astra"
    assert manifest["start_url"] == "/" and manifest["scope"] == "/"
    assert manifest["display"] == "standalone"
    assert manifest["theme_color"] == "#080A10"
    assert manifest["icons"]
    for icon in manifest["icons"]:
        assert (FRONTEND / icon["src"].lstrip("/")).is_file()


def test_pwa_service_worker_never_caches_api():
    sw = (FRONTEND / "sw.js").read_text(encoding="utf-8")
    assert 'startsWith("/api/")' in sw
    assert 'request.method !== "GET"' in sw
    assert "/offline.html" in sw
    shell = sw.split("const SHELL = [")[1].split("]")[0]
    assert "/api" not in shell


def test_pwa_offline_page_exists():
    offline = (FRONTEND / "offline.html").read_text(encoding="utf-8")
    assert "sem conexão" in offline
    assert "location.reload()" in offline
