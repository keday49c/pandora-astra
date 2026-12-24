"""Marketplace de extensões/agentes declarativos.

Catálogo curado sobre as extensões declarativas existentes: instalar,
ativar/desativar e remover por usuário (persistido e isolado), cota de
instaladas e plano mínimo conferidos no backend, sem código arbitrário
e sem cobrança avulsa.
"""
from pathlib import Path

from app import db
from app.services import marketplace as market_svc
from tests.conftest import register

REPO = Path(__file__).resolve().parent.parent
CATALOG = "/api/v1/extensions/marketplace/catalog"


def _item(client, slug):
    items = client.get(CATALOG).json()["items"]
    return next(i for i in items if i["slug"] == slug)


def _install(client, slug, **payload):
    return client.post(
        f"/api/v1/extensions/marketplace/{slug}/install", json=payload)


def _as_free_user():
    """Primeiro cadastro é OWNER; rebaixa para testar plano/cota Free."""
    db.execute("UPDATE users SET role = 'USER', plan_id = 'free'")


def _login(client, email, password="senha-forte-1"):
    resp = client.post("/api/v1/auth/login",
                       json={"email": email, "password": password})
    assert resp.status_code == 200, resp.text


# ---------------------------------------------------------------- catálogo

def test_catalog_requires_auth_and_is_declarative(client):
    assert client.get(CATALOG).status_code == 401
    register(client)
    data = client.get(CATALOG).json()
    assert data["catalog_total"] >= 10
    assert data["total"] == data["catalog_total"]
    assert data["declarative_only"] is True
    kinds = {i["kind"] for i in data["items"]}
    assert kinds == {"agente", "extensao"}
    assert data["categories"] and data["kinds"]
    for item in data["items"]:
        assert item["installed"] is False
        assert item["tools"] == []  # sem webhook no catálogo curado
        assert item["permissions"] == ["prompts.use"]
        assert item["prompt_templates"]
        for tpl in item["prompt_templates"]:
            assert tpl["variables"] and tpl["template"]
    # nenhum item do catálogo carrega campo de código executável
    forbidden = {"code", "script", "eval", "exec", "command", "shell",
                 "entrypoint", "handler", "function", "javascript",
                 "python", "wasm", "binary"}

    def walk(node):
        if isinstance(node, dict):
            assert not (set(node) & forbidden)
            for value in node.values():
                walk(value)
        elif isinstance(node, list):
            for value in node:
                walk(value)

    for entry in market_svc.CATALOG:
        walk(entry["manifest"])


def test_catalog_filters(owner):
    by_kind = owner.get(CATALOG, params={"kind": "agente"}).json()
    assert by_kind["items"]
    assert all(i["kind"] == "agente" for i in by_kind["items"])
    by_cat = owner.get(CATALOG, params={"category": "Escrita"}).json()
    assert by_cat["items"]
    assert all(i["category"] == "Escrita" for i in by_cat["items"])
    by_q = owner.get(CATALOG, params={"q": "resumo"}).json()
    assert any(i["slug"] == "astra.resumo-rapido" for i in by_q["items"])
    empty = owner.get(CATALOG, params={"q": "zzz-inexistente"}).json()
    assert empty["items"] == [] and empty["total"] == 0


# ------------------------------------------------------- instalar/usar/remover

def test_install_toggle_render_remove(owner):
    created = _install(owner, "astra.resumo-rapido")
    assert created.status_code == 201, created.text
    item = created.json()["item"]
    assert created.json()["created"] is True
    assert item["installed"] is True and item["enabled"] is True
    installation_id = item["installation_id"]
    assert _item(owner, "astra.resumo-rapido")["installed"] is True
    assert owner.get(CATALOG).json()["quota"]["used"] == 1

    # reinstalar é idempotente: mesma instalação, sem cota nova
    again = _install(owner, "astra.resumo-rapido")
    assert again.status_code == 200 and again.json()["created"] is False
    assert again.json()["item"]["installation_id"] == installation_id
    assert owner.get(CATALOG).json()["quota"]["used"] == 1

    rendered = owner.post(
        f"/api/v1/extensions/{installation_id}/prompts/resumir/render",
        json={"variables": {"texto": "um texto longo", "topicos": 3}})
    assert rendered.status_code == 200, rendered.text
    assert "um texto longo" in rendered.json()["rendered"]

    disabled = owner.patch("/api/v1/extensions/marketplace/astra.resumo-rapido",
                           json={"enabled": False})
    assert disabled.json()["item"]["enabled"] is False
    assert owner.post(
        f"/api/v1/extensions/{installation_id}/prompts/resumir/render",
        json={"variables": {"texto": "x", "topicos": 1}}
    ).status_code == 409
    owner.patch("/api/v1/extensions/marketplace/astra.resumo-rapido",
                json={"enabled": True})

    removed = owner.delete("/api/v1/extensions/marketplace/astra.resumo-rapido")
    assert removed.status_code == 200
    assert _item(owner, "astra.resumo-rapido")["installed"] is False
    assert owner.get("/api/v1/extensions").json()["extensions"] == []
    assert owner.delete(
        "/api/v1/extensions/marketplace/astra.resumo-rapido"
    ).status_code == 404


def test_install_without_grant_cannot_render(owner):
    created = _install(owner, "astra.tradutor", granted_permissions=[])
    assert created.status_code == 201, created.text
    installation_id = created.json()["item"]["installation_id"]
    assert owner.post(
        f"/api/v1/extensions/{installation_id}/prompts/traduzir/render",
        json={"variables": {"texto": "olá", "idioma": "inglês"}}
    ).status_code == 403
    # permissão não declarada no item é recusada
    assert _install(owner, "astra.tradutor",
                    granted_permissions=["webhooks.call"]).status_code == 422
    granted = owner.put(f"/api/v1/extensions/{installation_id}/grants",
                        json={"granted_permissions": ["prompts.use"],
                              "approved_webhook_hosts": []})
    assert granted.status_code == 200
    assert owner.post(
        f"/api/v1/extensions/{installation_id}/prompts/traduzir/render",
        json={"variables": {"texto": "olá", "idioma": "inglês"}}
    ).status_code == 200


def test_unknown_slug_404(owner):
    assert _install(owner, "astra.nao-existe").status_code == 404
    assert owner.patch("/api/v1/extensions/marketplace/astra.nao-existe",
                       json={"enabled": True}).status_code == 404
    assert owner.delete(
        "/api/v1/extensions/marketplace/astra.nao-existe").status_code == 404


def test_update_available_and_reinstall_updates(owner):
    created = _install(owner, "astra.checklist-projeto")
    installation_id = created.json()["item"]["installation_id"]
    db.execute("UPDATE user_extensions SET version = '0.9.0' WHERE id = ?",
               (installation_id,))
    item = _item(owner, "astra.checklist-projeto")
    assert item["update_available"] is True
    assert item["installed_version"] == "0.9.0"
    updated = _install(owner, "astra.checklist-projeto")
    assert updated.json()["created"] is False
    assert updated.json()["item"]["installed_version"] == item["version"]
    assert updated.json()["item"]["update_available"] is False


# ------------------------------------------------------------------ isolamento

def test_isolation_between_users(owner):
    mine = _install(owner, "astra.gerador-ideias").json()["item"]
    register(owner, email="outra@exemplo.com", name="Outra")
    theirs = _item(owner, "astra.gerador-ideias")
    assert theirs["installed"] is False
    # não remove nem desativa a instalação de outro usuário
    assert owner.delete(
        "/api/v1/extensions/marketplace/astra.gerador-ideias"
    ).status_code == 404
    assert owner.patch("/api/v1/extensions/marketplace/astra.gerador-ideias",
                       json={"enabled": False}).status_code == 404
    own = _install(owner, "astra.gerador-ideias").json()["item"]
    assert own["installation_id"] != mine["installation_id"]
    # a instalação do primeiro usuário segue intacta e ativa
    _login(owner, "dono@exemplo.com")
    back = _item(owner, "astra.gerador-ideias")
    assert back["installed"] is True and back["enabled"] is True
    assert back["installation_id"] == mine["installation_id"]


# ------------------------------------------------------------------ cotas/plano

def test_free_plan_quota_backend_enforced(owner):
    _as_free_user()
    free_items = [i["slug"] for i in owner.get(CATALOG).json()["items"]
                  if i["min_plan"] == "free"]
    assert len(free_items) >= 4
    for slug in free_items[:3]:
        assert _install(owner, slug).status_code == 201
    quota = owner.get(CATALOG).json()["quota"]
    assert quota == {"used": 3, "limit": 3, "remaining": 0,
                     "plan_id": "free", "plan_name": "Grátis"}
    blocked = _install(owner, free_items[3])
    assert blocked.status_code == 429
    # remover libera vaga e a instalação volta a funcionar
    assert owner.delete(
        f"/api/v1/extensions/marketplace/{free_items[0]}").status_code == 200
    assert _install(owner, free_items[3]).status_code == 201


def test_min_plan_gate_and_owner_bypass(owner):
    # OWNER instala item Pro sem trava de plano
    assert _item(owner, "astra.analista-dados")["plan_allowed"] is True
    assert _install(owner, "astra.analista-dados").status_code == 201
    owner.delete("/api/v1/extensions/marketplace/astra.analista-dados")

    _as_free_user()
    item = _item(owner, "astra.analista-dados")
    assert item["plan_allowed"] is False and item["min_plan"] == "pro"
    refused = _install(owner, "astra.analista-dados")
    assert refused.status_code == 403
    assert "Pro" in refused.json()["error"]["message"]
    # upgrade de plano libera a instalação (backend, não só a UI)
    db.execute("UPDATE users SET plan_id = 'pro'")
    assert _install(owner, "astra.analista-dados").status_code == 201


# ------------------------------------------------------------------ frontend

def test_frontend_marketplace_wired():
    index = (REPO / "frontend" / "index.html").read_text(encoding="utf-8")
    app_js = (REPO / "frontend" / "app.js").read_text(encoding="utf-8")
    styles = (REPO / "frontend" / "styles.css").read_text(encoding="utf-8")
    assert 'data-view="marketplace"' in index
    assert "renderMarketplace" in app_js
    assert "marketplace: renderMarketplace" in app_js
    assert "/extensions/marketplace/catalog" in app_js
    assert "/install" in app_js and "data-market-remove" in app_js
    assert "data-market-toggle" in app_js and "data-market-render" in app_js
    # responsivo + temas: grade fluida e tokens claro/escuro existentes
    assert ".marketplace-grid" in styles
    assert "minmax(min(310px,100%),1fr)" in styles
    assert "@media(max-width:820px)" in styles
