"""Perfil configurável ponta a ponta."""
import io
import zipfile

from fastapi.testclient import TestClient

from tests.conftest import register

PNG_1PX = bytes.fromhex(
    "89504e470d0a1a0a0000000d49484452000000010000000108060000001f15c489"
    "0000000a49444154789c63000100000500010d0a2db40000000049454e44ae426082")


def test_perfil_completo(client, monkeypatch):
    register(client)
    p = client.get("/api/v1/profile")
    assert p.status_code == 200, p.text
    assert p.json()["plan"]["id"] == "business"  # OWNER entitlement
    assert p.json()["usage"]["ai_daily_limit"] == 3000
    assert p.json()["sessions"][0]["current"] is True

    resp = client.patch("/api/v1/profile", json={
        "name": "David Perfil", "bio": "Criador da Pandora Astra",
        "language": "pt-BR", "theme": "light", "ai_tone": "direto",
        "default_mode": "pro"})
    assert resp.status_code == 200
    assert resp.json()["user"]["name"] == "David Perfil"
    assert resp.json()["theme"] == "light"
    assert client.get("/api/v1/auth/me").json()["user"]["name"] == "David Perfil"

    resp = client.post("/api/v1/profile/avatar",
                       files={"file": ("foto.png", PNG_1PX, "image/png")})
    assert resp.status_code == 200 and resp.json()["avatar_url"]
    avatar = client.get(resp.json()["avatar_url"])
    assert avatar.status_code == 200 and avatar.content == PNG_1PX
    assert client.post("/api/v1/profile/avatar",
                       files={"file": ("x.png", b"nao-e-imagem", "image/png")}
                       ).status_code == 422

    # Troca de e-mail com confirmação (captura o link enviado).
    sent = {}
    import app.services.email as email_service
    monkeypatch.setattr(email_service, "send_email",
                        lambda settings, to, subject, plain, html:
                        sent.update(to=to, plain=plain) or "id")
    resp = client.post("/api/v1/profile/email-change", json={
        "new_email": "novo@exemplo.com", "password": "senha-forte-1"})
    assert resp.status_code == 200, resp.text
    assert sent["to"] == "novo@exemplo.com"
    token = sent["plain"].split("token=")[1].split()[0].strip()
    assert client.get("/api/v1/profile").json()["pending_email"] == "novo@exemplo.com"
    resp = client.post("/api/v1/profile/email-change/confirm", json={"token": token})
    assert resp.status_code == 200
    assert client.get("/api/v1/profile").json()["user"]["email"] == "novo@exemplo.com"

    # Senha + sessões.
    other = TestClient(client.app)
    assert other.post("/api/v1/auth/login", json={
        "email": "novo@exemplo.com", "password": "senha-forte-1"}).status_code == 200
    resp = client.post("/api/v1/profile/password", json={
        "current_password": "senha-forte-1", "new_password": "senha-nova-2"})
    assert resp.status_code == 200
    assert other.get("/api/v1/auth/me").status_code == 401

    # Export ZIP real.
    export = client.get("/api/v1/profile/export")
    assert export.status_code == 200
    with zipfile.ZipFile(io.BytesIO(export.content)) as zf:
        assert "meus-dados.json" in zf.namelist()

    # Página e entrada visível.
    assert client.get("/perfil").status_code == 200
    index = client.get("/").text
    assert 'id="user-chip"' in index and "Meu perfil" in index
    assert "renderProfile" in client.get("/app.js").text


def test_excluir_conta_usuario_comum(client):
    register(client)  # OWNER
    other = TestClient(client.app)
    register(other, "apagar@exemplo.com", "Apagar")
    assert other.post("/api/v1/profile/delete-account", json={
        "password": "senha-forte-1", "confirm": "EXCLUIR"}).status_code == 200
    assert other.get("/api/v1/auth/me").status_code == 401
    # OWNER protegido contra exclusão acidental.
    assert client.post("/api/v1/profile/delete-account", json={
        "password": "senha-forte-1", "confirm": "EXCLUIR"}).status_code == 422
