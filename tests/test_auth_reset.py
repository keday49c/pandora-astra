"""Regressão do bug de login 2026-12-23: cadastro, entrada direta e
redefinição de senha com token de uso único (hash no banco, expiração)."""
from datetime import datetime, timedelta, timezone

from fastapi.testclient import TestClient

from app import db
from app.main import create_app
from app.security import create_password_reset_token
from tests.conftest import make_settings, register


def test_cadastro_entra_direto_e_duplicado_da_409(client):
    resp = register(client, "Dono@Exemplo.com ")
    assert resp.json()["user"]["role"] == "OWNER"
    # Sessão do cadastro já vale (entra direto, sem novo login).
    assert client.get("/api/v1/auth/me").status_code == 200
    dup = client.post(
        "/api/v1/auth/register",
        json={"name": "Outro", "email": "dono@exemplo.com", "password": "outra-senha-1", "accept_terms": True},
    )
    assert dup.status_code == 409


def test_login_normaliza_email_e_rejeita_senha_errada(client):
    register(client, "Dono@Exemplo.com")
    client.post("/api/v1/auth/logout")
    bad = client.post(
        "/api/v1/auth/login",
        json={"email": "dono@exemplo.com", "password": "senha-errada-1"},
    )
    assert bad.status_code == 401
    ok = client.post(
        "/api/v1/auth/login",
        json={"email": "  DONO@exemplo.COM ", "password": "senha-forte-1"},
    )
    assert ok.status_code == 200
    assert client.get("/api/v1/auth/me").status_code == 200


def test_reset_token_uso_unico_entra_direto_e_invalida_sessoes(tmp_path):
    app = create_app(make_settings(tmp_path))
    with TestClient(app) as dono, TestClient(app) as navegador:
        register(dono)
        user_id = dono.get("/api/v1/auth/me").json()["user"]["id"]
        token = create_password_reset_token(user_id)
        # No banco fica só o hash, nunca o token puro.
        row = db.query_one("SELECT token_hash FROM password_reset_tokens")
        assert row["token_hash"] != token and token not in row["token_hash"]
        check = navegador.post(
            "/api/v1/auth/reset-password/check", json={"token": token}
        )
        assert check.status_code == 200 and check.json()["valid"] is True
        resp = navegador.post(
            "/api/v1/auth/reset-password",
            json={"token": token, "password": "nova-senha-2"},
        )
        assert resp.status_code == 200, resp.text
        # Entra direto com a nova sessão...
        assert navegador.get("/api/v1/auth/me").status_code == 200
        # ...e a sessão antiga foi invalidada.
        assert dono.get("/api/v1/auth/me").status_code == 401
        # Reuso do mesmo token é negado.
        reuse = navegador.post(
            "/api/v1/auth/reset-password",
            json={"token": token, "password": "outra-senha-3"},
        )
        assert reuse.status_code == 400
        # Senha antiga não entra mais; a nova entra.
        navegador.post("/api/v1/auth/logout")
        old = navegador.post(
            "/api/v1/auth/login",
            json={"email": "dono@exemplo.com", "password": "senha-forte-1"},
        )
        assert old.status_code == 401
        new = navegador.post(
            "/api/v1/auth/login",
            json={"email": "dono@exemplo.com", "password": "nova-senha-2"},
        )
        assert new.status_code == 200


def test_reset_token_expirado_e_invalido_sao_negados(client):
    register(client)
    user_id = client.get("/api/v1/auth/me").json()["user"]["id"]
    token = create_password_reset_token(user_id)
    past = (datetime.now(timezone.utc) - timedelta(minutes=1)).isoformat()
    db.execute("UPDATE password_reset_tokens SET expires_at = ?", (past,))
    expired = client.post(
        "/api/v1/auth/reset-password",
        json={"token": token, "password": "nova-senha-2"},
    )
    assert expired.status_code == 400
    invalid = client.post(
        "/api/v1/auth/reset-password",
        json={"token": "token-que-nao-existe-123456", "password": "nova-senha-2"},
    )
    assert invalid.status_code == 400
    # A senha original continua valendo.
    client.post("/api/v1/auth/logout")
    ok = client.post(
        "/api/v1/auth/login",
        json={"email": "dono@exemplo.com", "password": "senha-forte-1"},
    )
    assert ok.status_code == 200


def test_pagina_redefinir_senha_e_servida(client):
    resp = client.get("/redefinir-senha?token=abc")
    assert resp.status_code == 200
    assert "reset-form" in resp.text


def test_login_cadastro_e_reset_sao_telas_separadas(client):
    for rota in ("/", "/entrar", "/login", "/cadastro", "/recuperar-senha",
                 "/redefinir-senha"):
        resp = client.get(rota)
        assert resp.status_code == 200, rota
        assert resp.headers.get("cache-control") == "no-store", rota
    html = client.get("/entrar").text
    # Sem abas e sem formulário único de auth
    assert "auth-tabs" not in html and 'id="auth-form"' not in html
    # Login: só e-mail (username) e senha atual, sem campo Nome
    login = html.split('id="login-view"')[1].split('id="register-view"')[0]
    assert 'autocomplete="username"' in login
    assert 'autocomplete="current-password"' in login
    assert "Nome" not in login and 'href="/cadastro"' in login
    assert 'href="/recuperar-senha"' in login
    # Cadastro: nome, e-mail, senha nova + confirmação
    cadastro = html.split('id="register-view"')[1].split('id="reset-view"')[0]
    assert 'autocomplete="name"' in cadastro
    assert 'autocomplete="email"' in cadastro
    assert cadastro.count('autocomplete="new-password"') == 2
    assert 'href="/entrar"' in cadastro
    # Reset: tela própria, só nova senha, sem nome/e-mail/abas
    reset = html.split('id="reset-view"')[1].split('id="recovery-view"')[0]
    assert "Nova senha" in reset and "Salvar nova senha e entrar" in reset
    assert "E-mail" not in reset and "Nome" not in reset
    assert 'name="nova-senha-astra"' in reset


def test_app_js_sem_cache_e_com_timeout(client):
    resp = client.get("/app.js")
    assert resp.status_code == 200
    assert resp.headers.get("cache-control") == "no-store"
    assert "AbortSignal.timeout" in resp.text
    assert "tab-login" not in resp.text and "setAuthMode" not in resp.text


def test_css_hidden_nao_e_anulado_por_display_flex(client):
    css = client.get("/styles.css").text
    assert "[hidden]{display:none!important}" in css.replace(" ", "")


def test_recuperar_senha_tem_campo_e_botao_visiveis(client):
    html = client.get("/recuperar-senha").text
    recovery = html.split('id="recovery-view"')[1].split('id="shell"')[0]
    assert 'id="recovery-form"' in recovery
    assert 'id="recovery-email"' in recovery and 'type="email"' in recovery
    assert "Enviar link de redefinição" in recovery
    assert "ao suporte" not in recovery
    js = client.get("/app.js").text
    assert "/api/v1/auth/forgot-password" in js


def test_forgot_password_envia_email_e_nao_enumera(client, monkeypatch):
    from app.routers import auth as auth_router
    auth_router._forgot_hits.clear()
    register(client)
    enviados = []
    import app.services.email as email_service

    def fake_send(settings, to, name, reset_url):
        enviados.append((to, reset_url))
        return "op-1"

    monkeypatch.setattr(email_service, "send_password_reset_email", fake_send)
    ok = client.post("/api/v1/auth/forgot-password",
                     json={"email": "Dono@Exemplo.com"})
    assert ok.status_code == 200
    assert len(enviados) == 1 and enviados[0][0] == "dono@exemplo.com"
    assert "/redefinir-senha?token=" in enviados[0][1]
    # Token do e-mail funciona de verdade (uso único).
    token = enviados[0][1].split("token=")[1]
    check = client.post("/api/v1/auth/reset-password/check", json={"token": token})
    assert check.status_code == 200
    # Conta inexistente: mesma resposta, nenhum e-mail.
    ghost = client.post("/api/v1/auth/forgot-password",
                        json={"email": "ninguem@exemplo.com"})
    assert ghost.status_code == 200
    assert ghost.json() == ok.json()
    assert len(enviados) == 1


def test_forgot_password_rate_limit(client, monkeypatch):
    from app.routers import auth as auth_router
    auth_router._forgot_hits.clear()
    register(client)
    enviados = []
    import app.services.email as email_service
    monkeypatch.setattr(
        email_service, "send_password_reset_email",
        lambda settings, to, name, url: enviados.append(to) or "op",
    )
    for _ in range(5):
        resp = client.post("/api/v1/auth/forgot-password",
                           json={"email": "dono@exemplo.com"})
        assert resp.status_code == 200  # resposta igual mesmo limitado
    assert len(enviados) == 3  # teto por e-mail/hora
