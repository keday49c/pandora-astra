"""Seções 43/50/52/59: multi-workspace, command palette (busca),
IA local e extensões declarativas.

Os routers ainda não estão no main (integração em outra frente): o
fixture monta o app e inclui os três routers novos.
"""
import json
from pathlib import Path

import httpx
import pytest
from fastapi.testclient import TestClient

from app import db
from app.main import create_app
from app.routers import extensions as extensions_router
from app.routers import local_ai as local_ai_router
from app.routers import workspaces as workspaces_router
from app.services import extensions as ext_svc
from app.services import local_ai as local_svc
from tests.conftest import make_settings, register

REPO = Path(__file__).resolve().parent.parent


@pytest.fixture()
def client(tmp_path):
    app = create_app(make_settings(tmp_path))
    app.include_router(workspaces_router.router)
    app.include_router(local_ai_router.router)
    app.include_router(extensions_router.router)
    with TestClient(app, headers={"X-Requested-With": "PandoraAstra"}) as c:
        yield c
    local_svc.set_transport_for_tests(None)
    ext_svc.set_transport_for_tests(None)


@pytest.fixture()
def owner(client):
    register(client)
    return client


def _as_free_user():
    """Primeiro cadastro é OWNER; rebaixa para testar cotas do Free."""
    db.execute("UPDATE users SET role = 'USER', plan_id = 'free'")


def _second_user(client, email="outra@exemplo.com"):
    register(client, email=email, name="Outra")


# ------------------------------------------------------------ workspaces

def test_workspace_crud_switch_archive(owner):
    listing = owner.get("/api/v1/workspaces").json()
    assert len(listing["workspaces"]) == 1
    first = listing["workspaces"][0]
    assert first["is_active"] is True
    assert listing["quota"]["limit"] >= 1

    created = owner.post("/api/v1/workspaces",
                         json={"name": "Cliente X", "description": "jobs"})
    assert created.status_code == 201, created.text
    second = created.json()["workspace"]
    assert second["is_active"] is True  # switch=True por padrão

    dup = owner.post("/api/v1/workspaces", json={"name": "cliente x"})
    assert dup.status_code == 409

    renamed = owner.patch(f"/api/v1/workspaces/{second['id']}",
                          json={"name": "Cliente Y"})
    assert renamed.status_code == 200
    assert renamed.json()["workspace"]["name"] == "Cliente Y"

    switched = owner.post(f"/api/v1/workspaces/{first['id']}/switch")
    assert switched.json()["active_workspace_id"] == first["id"]
    assert owner.get("/api/v1/workspaces/active").json()[
        "active_workspace_id"] == first["id"]

    archived = owner.post(f"/api/v1/workspaces/{first['id']}/archive")
    assert archived.status_code == 200, archived.text
    # ativo cai para o outro workspace não arquivado
    assert archived.json()["active_workspace_id"] == second["id"]
    names = [w["name"] for w in
             owner.get("/api/v1/workspaces").json()["workspaces"]]
    assert names == ["Cliente Y"]
    with_archived = owner.get(
        "/api/v1/workspaces?include_archived=true").json()["workspaces"]
    assert len(with_archived) == 2

    # arquivado não vira ativo; desarquivar volta
    assert owner.post(
        f"/api/v1/workspaces/{first['id']}/switch").status_code == 409
    assert owner.post(
        f"/api/v1/workspaces/{first['id']}/unarchive").status_code == 200


def test_workspace_last_active_cannot_archive(owner):
    only = owner.get("/api/v1/workspaces").json()["workspaces"][0]
    resp = owner.post(f"/api/v1/workspaces/{only['id']}/archive")
    assert resp.status_code == 409


def test_workspace_quota_free(owner):
    _as_free_user()
    resp = owner.post("/api/v1/workspaces", json={"name": "Segundo"})
    assert resp.status_code == 429
    assert "Limite de workspaces" in resp.json()["error"]["message"]


def test_workspace_isolation_and_project_move(owner):
    second_ws = owner.post("/api/v1/workspaces",
                           json={"name": "Trabalho"}).json()["workspace"]
    project = owner.post("/api/v1/projects",
                         json={"name": "Site do cliente"}).json()["project"]
    moved = owner.post(f"/api/v1/workspaces/{second_ws['id']}/projects",
                       json={"project_id": project["id"]})
    assert moved.status_code == 200, moved.text
    projects = owner.get(
        f"/api/v1/workspaces/{second_ws['id']}/projects").json()["projects"]
    assert [p["id"] for p in projects] == [project["id"]]

    _second_user(owner)  # troca a sessão para outra usuária
    assert owner.get("/api/v1/workspaces").json()["workspaces"][0][
        "id"] != second_ws["id"]
    assert owner.patch(f"/api/v1/workspaces/{second_ws['id']}",
                       json={"name": "Roubado"}).status_code == 404
    assert owner.post(
        f"/api/v1/workspaces/{second_ws['id']}/switch").status_code == 404
    assert owner.get(
        f"/api/v1/workspaces/{second_ws['id']}/projects").status_code == 404
    # projeto de outra pessoa não move nem aparece na busca
    own_ws = owner.get("/api/v1/workspaces").json()["workspaces"][0]
    assert owner.post(f"/api/v1/workspaces/{own_ws['id']}/projects",
                      json={"project_id": project["id"]}).status_code == 404
    assert owner.get("/api/v1/workspaces/search",
                     params={"q": "Site do cliente"}).json()["projects"] == []


def test_palette_search(owner):
    owner.post("/api/v1/projects", json={"name": "Loja Virtual"})
    owner.post("/api/v1/conversations", json={"title": "Loja: dúvidas"})
    owner.post("/api/v1/workspaces", json={"name": "Loja WS"})
    result = owner.get("/api/v1/workspaces/search",
                       params={"q": "loja"}).json()
    assert [p["name"] for p in result["projects"]] == ["Loja Virtual"]
    assert [c["title"] for c in result["conversations"]] == ["Loja: dúvidas"]
    assert [w["name"] for w in result["workspaces"]] == ["Loja WS"]
    # % é literal, não curinga
    assert owner.get("/api/v1/workspaces/search",
                     params={"q": "%"}).json()["projects"] == []


def test_command_palette_js_standalone():
    js = (REPO / "frontend/assets/command-palette.js").read_text()
    for needle in ("ctrlKey", "metaKey", "ArrowDown", "ArrowUp", "Escape",
                   "/workspaces/search", "/nova-conversa", "/novo-projeto",
                   "PandoraCommandPalette", "pandora:palette-open"):
        assert needle in js, needle


# --------------------------------------------------------------- IA local

def _mock_local(handler):
    local_svc.set_transport_for_tests(httpx.MockTransport(handler))


def test_local_ai_url_policy():
    assert local_svc.validate_base_url("192.168.0.10:11434") == \
        "http://192.168.0.10:11434/v1"
    assert local_svc.validate_base_url("http://localhost:1234/v1/") == \
        "http://localhost:1234/v1"
    assert local_svc.validate_base_url("http://meu-pc.local:11434") == \
        "http://meu-pc.local:11434/v1"
    for bad in ("https://api.openai.com/v1", "http://8.8.8.8:11434",
                "http://169.254.169.254/latest", "http://[fe80::1]:11434",
                "http://user:pass@192.168.0.10:11434",
                "http://192.168.0.10:11434/outro",
                "ftp://192.168.0.10"):
        with pytest.raises(local_svc.LocalAIError):
            local_svc.validate_base_url(bad)


def test_local_ai_crud_test_models_chat(owner):
    created = owner.post("/api/v1/local-ai/endpoints", json={
        "name": "Ollama", "base_url": "http://127.0.0.1:11434",
        "default_model": "llama3.1"})
    assert created.status_code == 201, created.text
    endpoint = created.json()["endpoint"]
    assert endpoint["base_url"] == "http://127.0.0.1:11434/v1"
    assert endpoint["api_key_stored"] is False
    assert endpoint["last_status"] == "never_tested"
    dup = owner.post("/api/v1/local-ai/endpoints", json={
        "name": "Outro", "base_url": "127.0.0.1:11434"})
    assert dup.status_code == 409
    public = owner.post("/api/v1/local-ai/endpoints", json={
        "name": "Nuvem", "base_url": "https://api.exemplo.com/v1"})
    assert public.status_code == 422

    seen = {}

    def handler(request):
        seen["auth"] = request.headers.get("authorization")
        if request.url.path.endswith("/models"):
            return httpx.Response(200, json={
                "data": [{"id": "llama3.1"}, {"id": "qwen2.5"}]})
        body = json.loads(request.content)
        assert body["model"] == "llama3.1"
        return httpx.Response(200, json={
            "model": "llama3.1",
            "choices": [{"message": {"content": "Olá do modelo local"}}],
            "usage": {"total_tokens": 12}})

    _mock_local(handler)
    tested = owner.post(f"/api/v1/local-ai/endpoints/{endpoint['id']}/test",
                        headers={"X-Local-AI-Key": "chave-local"})
    assert tested.status_code == 200, tested.text
    assert tested.json()["status"] == "ok"
    assert tested.json()["models"] == ["llama3.1", "qwen2.5"]
    assert seen["auth"] == "Bearer chave-local"  # usada, nunca salva
    listed = owner.get("/api/v1/local-ai").json()
    assert "chave-local" not in json.dumps(listed)
    assert listed["privacy"]["local_only"] is True

    models = owner.get(f"/api/v1/local-ai/endpoints/{endpoint['id']}/models")
    assert models.json()["model_count"] == 2

    chat = owner.post(f"/api/v1/local-ai/endpoints/{endpoint['id']}/chat",
                      json={"messages": [{"role": "user",
                                           "content": "Oi"}]})
    assert chat.status_code == 200, chat.text
    assert chat.json()["content"] == "Olá do modelo local"
    assert chat.json()["source"] == "local_endpoint"

    assert owner.delete(
        f"/api/v1/local-ai/endpoints/{endpoint['id']}").status_code == 200
    assert owner.get("/api/v1/local-ai").json()["endpoints"] == []


def test_local_ai_unreachable_honest_and_quota_refund(owner):
    endpoint = owner.post("/api/v1/local-ai/endpoints", json={
        "name": "Desligado", "base_url": "http://10.0.0.5:11434",
        "default_model": "m1"}).json()["endpoint"]

    def handler(request):
        raise httpx.ConnectError("refused", request=request)

    _mock_local(handler)
    tested = owner.post(f"/api/v1/local-ai/endpoints/{endpoint['id']}/test")
    assert tested.json()["status"] == "unreachable"
    assert tested.json()["reachable"] is False
    assert "127.0.0.1" in tested.json()["error"]
    chat = owner.post(f"/api/v1/local-ai/endpoints/{endpoint['id']}/chat",
                      json={"messages": [{"role": "user", "content": "Oi"}]})
    assert chat.status_code == 502
    # reserva reembolsada: saldo do dia volta a zero
    row = db.query_one(
        "SELECT COALESCE(SUM(quantity),0) AS s FROM usage_ledger"
        " WHERE kind IN ('local_ai','local_ai_refund')")
    assert int(row["s"]) == 0


def test_local_ai_isolation_and_endpoint_quota(owner):
    endpoint = owner.post("/api/v1/local-ai/endpoints", json={
        "name": "Meu", "base_url": "http://192.168.1.20:1234"}
    ).json()["endpoint"]
    _second_user(owner)
    assert owner.post(
        f"/api/v1/local-ai/endpoints/{endpoint['id']}/test").status_code == 404
    assert owner.delete(
        f"/api/v1/local-ai/endpoints/{endpoint['id']}").status_code == 404

    db.execute("UPDATE users SET role='USER', plan_id='free'"
               " WHERE email='outra@exemplo.com'")
    assert owner.post("/api/v1/local-ai/endpoints", json={
        "name": "Um", "base_url": "http://192.168.1.21:1234"}
    ).status_code == 201
    assert owner.post("/api/v1/local-ai/endpoints", json={
        "name": "Dois", "base_url": "http://192.168.1.22:1234"}
    ).status_code == 429


# -------------------------------------------------------------- extensões

PROMPT_MANIFEST = {
    "id": "acme.resumo", "name": "Resumo", "version": "1.2.0",
    "min_app_version": "0.6.0", "permissions": ["prompts.use"],
    "contributes": {"prompt_templates": [{
        "id": "resumir", "title": "Resumir",
        "template": "Resuma {{texto}} em {{topicos}} tópicos."}],
        "tools": []},
}

TOOL_MANIFEST = {
    "id": "acme.eco", "name": "Eco", "version": "1.0.0",
    "permissions": ["webhooks.call"],
    "contributes": {"prompt_templates": [], "tools": [{
        "id": "eco", "name": "Eco",
        "webhook_url": "https://hooks.exemplo.com/eco"}]},
}


def test_extension_install_render_and_permissions(owner):
    installed = owner.post("/api/v1/extensions", json={
        "manifest": PROMPT_MANIFEST, "granted_permissions": []})
    assert installed.status_code == 201, installed.text
    ext = installed.json()["extension"]
    # sem concessão explícita, não renderiza
    denied = owner.post(
        f"/api/v1/extensions/{ext['id']}/prompts/resumir/render",
        json={"variables": {"texto": "abc", "topicos": 3}})
    assert denied.status_code == 403

    granted = owner.put(f"/api/v1/extensions/{ext['id']}/grants", json={
        "granted_permissions": ["prompts.use"],
        "approved_webhook_hosts": []})
    assert granted.status_code == 200
    rendered = owner.post(
        f"/api/v1/extensions/{ext['id']}/prompts/resumir/render",
        json={"variables": {"texto": "abc", "topicos": 3}})
    assert rendered.json()["rendered"] == "Resuma abc em 3 tópicos."
    missing = owner.post(
        f"/api/v1/extensions/{ext['id']}/prompts/resumir/render",
        json={"variables": {"texto": "abc"}})
    assert missing.status_code == 422

    owner.patch(f"/api/v1/extensions/{ext['id']}", json={"enabled": False})
    assert owner.post(
        f"/api/v1/extensions/{ext['id']}/prompts/resumir/render",
        json={"variables": {"texto": "a", "topicos": 1}}
    ).status_code == 409
    assert owner.delete(f"/api/v1/extensions/{ext['id']}").status_code == 200
    assert owner.get("/api/v1/extensions").json()["extensions"] == []


def test_extension_manifest_rejections(owner):
    def install(manifest, **kw):
        payload = {"manifest": manifest, "granted_permissions": [],
                   "approved_webhook_hosts": []}
        payload.update(kw)
        return owner.post("/api/v1/extensions", json=payload)

    code = dict(PROMPT_MANIFEST, script="alert(1)")
    assert install(code).status_code == 422
    nested = json.loads(json.dumps(PROMPT_MANIFEST))
    nested["contributes"]["prompt_templates"][0]["code"] = "x=1"
    assert install(nested).status_code == 422
    future = dict(PROMPT_MANIFEST, min_app_version="99.0.0")
    assert install(future).status_code == 409
    old = dict(PROMPT_MANIFEST, max_app_version="0.1.0")
    assert install(old).status_code == 409
    bad_perm = dict(PROMPT_MANIFEST, permissions=["admin.total"])
    assert install(bad_perm).status_code == 422
    no_perm = dict(PROMPT_MANIFEST, permissions=[])
    assert install(no_perm).status_code == 422
    http_tool = json.loads(json.dumps(TOOL_MANIFEST))
    http_tool["contributes"]["tools"][0]["webhook_url"] = \
        "http://hooks.exemplo.com/eco"
    assert install(http_tool).status_code == 422
    private_tool = json.loads(json.dumps(TOOL_MANIFEST))
    private_tool["contributes"]["tools"][0]["webhook_url"] = \
        "https://169.254.169.254/eco"
    assert install(private_tool).status_code == 422
    # host não aprovado explicitamente
    assert install(TOOL_MANIFEST,
                   granted_permissions=["webhooks.call"]).status_code == 422


def test_extension_webhook_call_allowlist(owner, monkeypatch):
    monkeypatch.setattr(ext_svc, "_check_host_public", lambda host: None)
    installed = owner.post("/api/v1/extensions", json={
        "manifest": TOOL_MANIFEST,
        "granted_permissions": ["webhooks.call"],
        "approved_webhook_hosts": ["hooks.exemplo.com"]})
    assert installed.status_code == 201, installed.text
    ext = installed.json()["extension"]

    def handler(request):
        body = json.loads(request.content)
        assert body["tool"] == "eco"
        return httpx.Response(200, json={"eco": body["input"]})

    ext_svc.set_transport_for_tests(httpx.MockTransport(handler))
    called = owner.post(f"/api/v1/extensions/{ext['id']}/tools/eco/call",
                        json={"input": {"a": 1}})
    assert called.status_code == 200, called.text
    assert called.json()["result"] == {"eco": {"a": 1}}
    row = db.query_one(
        "SELECT status FROM extension_invocations ORDER BY id DESC")
    assert row["status"] == "ok"

    # revogar host aprovado bloqueia a chamada
    owner.put(f"/api/v1/extensions/{ext['id']}/grants", json={
        "granted_permissions": ["webhooks.call"],
        "approved_webhook_hosts": []})
    assert owner.post(f"/api/v1/extensions/{ext['id']}/tools/eco/call",
                      json={"input": {}}).status_code == 403


def test_extension_env_allowlist_and_ssrf_dns(owner, monkeypatch):
    monkeypatch.setenv("PANDORA_EXTENSION_WEBHOOK_HOSTS", "outro.exemplo.com")
    resp = owner.post("/api/v1/extensions", json={
        "manifest": TOOL_MANIFEST,
        "granted_permissions": ["webhooks.call"],
        "approved_webhook_hosts": ["hooks.exemplo.com"]})
    assert resp.status_code == 403
    monkeypatch.delenv("PANDORA_EXTENSION_WEBHOOK_HOSTS")

    # DNS que resolve para IP privado é recusado na chamada
    monkeypatch.setattr(
        ext_svc.socket, "getaddrinfo",
        lambda *a, **k: [(2, 1, 6, "", ("10.0.0.9", 443))])
    with pytest.raises(ext_svc.ExtensionError):
        ext_svc._check_host_public("hooks.exemplo.com")


def test_extension_isolation_and_quota(owner):
    ext = owner.post("/api/v1/extensions", json={
        "manifest": PROMPT_MANIFEST,
        "granted_permissions": ["prompts.use"]}).json()["extension"]
    _second_user(owner)
    assert owner.patch(f"/api/v1/extensions/{ext['id']}",
                       json={"enabled": False}).status_code == 404
    assert owner.delete(f"/api/v1/extensions/{ext['id']}").status_code == 404
    assert owner.get("/api/v1/extensions").json()["extensions"] == []

    db.execute("UPDATE users SET role='USER', plan_id='free'"
               " WHERE email='outra@exemplo.com'")
    for i in range(3):
        manifest = dict(PROMPT_MANIFEST, id=f"acme.ext{i}")
        assert owner.post("/api/v1/extensions", json={
            "manifest": manifest,
            "granted_permissions": ["prompts.use"]}).status_code == 201
    manifest = dict(PROMPT_MANIFEST, id="acme.ext3")
    assert owner.post("/api/v1/extensions", json={
        "manifest": manifest,
        "granted_permissions": ["prompts.use"]}).status_code == 429
