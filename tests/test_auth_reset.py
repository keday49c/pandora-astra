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
        json={"name": "Outro", "email": "dono@exemplo.com", "password": "outra-senha-1"},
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
