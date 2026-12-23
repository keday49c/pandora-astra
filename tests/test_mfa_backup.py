"""MFA OWNER (TOTP) + verificação de e-mail + backup/restore criptografado.

O router de MFA ainda não está no main.py (integração é de outra frente):
aqui ele é incluído explicitamente no app de teste, do mesmo jeito que a
integração documentada em app/routers/mfa.py fará.
"""
import base64
import hashlib
import json
import os
import sqlite3
import time
from pathlib import Path

import httpx
import pytest
from fastapi.testclient import TestClient

from app import db
from app.main import create_app
from app.routers import mfa as mfa_router
from app.services import backup as backup_service
from app.services import mfa as mfa_service
from tests.conftest import make_settings, register

TEST_KEY_B64 = base64.b64encode(b"K" * 32).decode()
OWNER_PW = "senha-forte-1"


@pytest.fixture()
def mfa_client(tmp_path, monkeypatch):
    monkeypatch.setenv("PANDORA_MFA_ENCRYPTION_KEY", TEST_KEY_B64)
    monkeypatch.setenv("PANDORA_BACKUP_KEY", TEST_KEY_B64)
    mfa_router._mfa_hits.clear()
    app = create_app(make_settings(tmp_path))
    app.include_router(mfa_router.router)
    with TestClient(app, headers={"X-Requested-With": "PandoraAstra"}) as c:
        yield c


@pytest.fixture()
def mfa_owner(mfa_client):
    register(mfa_client)
    return mfa_client


def _b32decode(value: str) -> bytes:
    return base64.b32decode(value + "=" * (-len(value) % 8))


def _setup_and_enable(client):
    resp = client.post("/api/v1/auth/mfa/setup", json={"password": OWNER_PW})
    assert resp.status_code == 200, resp.text
    secret = _b32decode(resp.json()["secret_base32"])
    code = mfa_service.totp(secret)
    resp = client.post("/api/v1/auth/mfa/enable",
                       json={"password": OWNER_PW, "code": code})
    assert resp.status_code == 200, resp.text
    return secret, resp.json()["recovery_codes"]


# ---------------------------------------------------------------- TOTP puro

def test_totp_vetores_rfc6238():
    secret = b"12345678901234567890"  # segredo do RFC 6238 (SHA-1)
    assert mfa_service.totp(secret, timestamp=59, digits=8) == "94287082"
    assert mfa_service.totp(secret, timestamp=1111111109, digits=8) == "07081804"
    assert mfa_service.totp(secret, timestamp=1234567890, digits=8) == "89005924"
    assert mfa_service.totp(secret, timestamp=59) == "287082"


def test_seal_unseal_ambos_algoritmos():
    key = b"K" * 32
    for alg in (backup_service.ALG_STDLIB, backup_service.ALG_AES_GCM):
        if alg == backup_service.ALG_AES_GCM and not backup_service._aesgcm_available():
            pytest.skip("cryptography não instalado neste ambiente")
        sealed = backup_service.seal_bytes(b"segredo", key, aad=b"x", alg=alg)
        assert "segredo" not in sealed
        assert backup_service.unseal_bytes(sealed, key, aad=b"x") == b"segredo"
        with pytest.raises(backup_service.BackupError):
            backup_service.unseal_bytes(sealed, b"Z" * 32, aad=b"x")
        with pytest.raises(backup_service.BackupError):
            backup_service.unseal_bytes(sealed, key, aad=b"outro")


# ------------------------------------------------------------------- MFA API

def test_mfa_fluxo_completo_owner(mfa_owner):
    status = mfa_owner.get("/api/v1/auth/mfa/status").json()
    assert status["enabled"] is False and status["is_owner"] is True
    assert status["email_verified"] is False

    # Setup exige senha certa.
    assert mfa_owner.post("/api/v1/auth/mfa/setup",
                          json={"password": "errada-123"}).status_code == 401
    resp = mfa_owner.post("/api/v1/auth/mfa/setup", json={"password": OWNER_PW})
    assert resp.status_code == 200, resp.text
    body = resp.json()
    assert body["otpauth_uri"].startswith("otpauth://totp/")
    assert body["secret_base32"] in body["otpauth_uri"]
    secret = _b32decode(body["secret_base32"])

    # Segredo em repouso está cifrado, nunca em claro/base32.
    row = db.query_one("SELECT * FROM user_mfa")
    assert row["pending_secret_enc"].startswith("v1.")
    assert body["secret_base32"] not in row["pending_secret_enc"]

    # Código errado não ativa.
    assert mfa_owner.post("/api/v1/auth/mfa/enable", json={
        "password": OWNER_PW, "code": "000000"}).status_code in (400, 401)

    code = mfa_service.totp(secret)
    resp = mfa_owner.post("/api/v1/auth/mfa/enable",
                          json={"password": OWNER_PW, "code": code})
    assert resp.status_code == 200, resp.text
    recovery = resp.json()["recovery_codes"]
    assert len(recovery) == 10
    # No banco, só hash dos códigos de recuperação.
    hashes = {r["code_hash"] for r in db.query_all(
        "SELECT code_hash FROM mfa_recovery_codes")}
    assert recovery[0] not in hashes
    assert hashlib.sha256(
        recovery[0].replace("-", "").encode()).hexdigest() in hashes

    status = mfa_owner.get("/api/v1/auth/mfa/status").json()
    assert status["enabled"] is True
    assert status["recovery_codes_remaining"] == 10


def test_mfa_login_exige_codigo_e_antireplay(mfa_owner):
    secret, recovery = _setup_and_enable(mfa_owner)
    user = db.query_one("SELECT * FROM users WHERE role = 'OWNER'")
    assert mfa_service.login_requires_mfa(user) is True
    with pytest.raises(mfa_service.MfaRequired):
        mfa_service.assert_login_mfa(user, None)
    with pytest.raises(mfa_service.MfaInvalid):
        mfa_service.assert_login_mfa(user, "000000")
    # Código do passo seguinte (janela ±1) ainda não foi usado: aceita.
    next_code = mfa_service.totp(secret, timestamp=time.time() + 30)
    mfa_service.assert_login_mfa(user, next_code)
    # Replay do mesmo código: recusado.
    with pytest.raises(mfa_service.MfaInvalid):
        mfa_service.assert_login_mfa(user, next_code)
    # Código de recuperação funciona uma única vez.
    mfa_service.assert_login_mfa(user, recovery[0])
    with pytest.raises(mfa_service.MfaInvalid):
        mfa_service.assert_login_mfa(user, recovery[0])


def test_mfa_desativar_e_regenerar(mfa_owner):
    secret, recovery = _setup_and_enable(mfa_owner)
    # Sem senha certa / sem código: não desativa.
    code = mfa_service.totp(secret, timestamp=time.time() + 30)
    assert mfa_owner.post("/api/v1/auth/mfa/disable", json={
        "password": "errada-123", "code": code}).status_code == 401
    assert mfa_owner.post("/api/v1/auth/mfa/disable", json={
        "password": OWNER_PW, "code": "000000"}).status_code == 401
    # Regenerar invalida os códigos antigos.
    resp = mfa_owner.post("/api/v1/auth/mfa/recovery-codes/regenerate",
                          json={"password": OWNER_PW, "code": code})
    assert resp.status_code == 200, resp.text
    new_codes = resp.json()["recovery_codes"]
    assert set(new_codes).isdisjoint(recovery)
    # Desativar com código de recuperação novo.
    resp = mfa_owner.post("/api/v1/auth/mfa/disable", json={
        "password": OWNER_PW, "code": new_codes[0]})
    assert resp.status_code == 200 and resp.json()["enabled"] is False
    user = db.query_one("SELECT * FROM users WHERE role = 'OWNER'")
    assert mfa_service.login_requires_mfa(user) is False
    mfa_service.assert_login_mfa(user, None)  # sem MFA, login passa


def test_mfa_somente_owner(mfa_client):
    register(mfa_client)  # OWNER
    other = TestClient(mfa_client.app,
                       headers={"X-Requested-With": "PandoraAstra"})
    register(other, email="user@exemplo.com", name="User")
    assert other.post("/api/v1/auth/mfa/setup",
                      json={"password": OWNER_PW}).status_code == 403


def test_mfa_sem_chave_recusa_503(tmp_path, monkeypatch):
    monkeypatch.delenv("PANDORA_MFA_ENCRYPTION_KEY", raising=False)
    monkeypatch.delenv("PANDORA_BACKUP_KEY", raising=False)
    app = create_app(make_settings(tmp_path))
    app.include_router(mfa_router.router)
    with TestClient(app, headers={"X-Requested-With": "PandoraAstra"}) as c:
        register(c)
        resp = c.post("/api/v1/auth/mfa/setup", json={"password": OWNER_PW})
        assert resp.status_code == 503
        assert c.get("/api/v1/auth/mfa/status").json()["enabled"] is False


# ------------------------------------------------------- verificação e-mail

def test_email_verificacao_fluxo_e_uso_unico(mfa_owner):
    user = db.query_one("SELECT * FROM users WHERE role = 'OWNER'")
    token = mfa_service.create_email_verification(user, enforce_rate_limit=False)
    # No banco só o hash.
    row = db.query_one("SELECT * FROM email_verifications ORDER BY rowid DESC LIMIT 1")
    assert row["token_hash"] == hashlib.sha256(token.encode()).hexdigest()
    assert token not in row["token_hash"]

    resp = mfa_owner.post("/api/v1/auth/email-verification/confirm",
                          json={"token": token})
    assert resp.status_code == 200 and resp.json()["email_verified"] is True
    assert mfa_owner.get("/api/v1/auth/mfa/status").json()["email_verified"] is True
    # Reuso do mesmo token: recusado.
    assert mfa_owner.post("/api/v1/auth/email-verification/confirm",
                          json={"token": token}).status_code == 400
    # Token inventado: recusado.
    assert mfa_owner.post("/api/v1/auth/email-verification/confirm",
                          json={"token": "x" * 40}).status_code == 400


def test_email_verificacao_expirado_e_rate_limit(mfa_owner, monkeypatch):
    user = db.query_one("SELECT * FROM users WHERE role = 'OWNER'")
    token = mfa_service.create_email_verification(user, enforce_rate_limit=False)
    db.execute("UPDATE email_verifications SET expires_at = '2000-01-01T00:00:00+00:00'")
    with pytest.raises(mfa_service.MfaInvalid):
        mfa_service.verify_email_token(token)

    # Rate-limit de reenvio: segundo pedido imediato é barrado...
    db.execute("DELETE FROM email_verifications")
    mfa_service.create_email_verification(user)
    with pytest.raises(mfa_service.RateLimited) as exc:
        mfa_service.create_email_verification(user)
    assert exc.value.retry_after_seconds >= 1

    # ...e o endpoint sem e-mail configurado responde 503 honesto.
    resp = mfa_owner.post("/api/v1/auth/email-verification/resend")
    assert resp.status_code == 503


def test_email_resend_envia_pelo_servico_existente(tmp_path, monkeypatch):
    monkeypatch.setenv("PANDORA_MFA_ENCRYPTION_KEY", TEST_KEY_B64)
    sent = {}
    monkeypatch.setattr(
        "app.services.email.send_email",
        lambda settings, to, subject, plain, html: sent.update(
            to=to, subject=subject, plain=plain) or "op-1")
    settings = make_settings(
        tmp_path, azure_email_endpoint="https://mail.example",
        azure_email_sender="contato@mail.lamayoai.com")
    app = create_app(settings)
    app.include_router(mfa_router.router)
    with TestClient(app, headers={"X-Requested-With": "PandoraAstra"}) as c:
        register(c)  # cadastro já dispara verificação (integração)
        # Simula o intervalo mínimo de reenvio já passado.
        db.execute("UPDATE email_verifications SET created_at ="
                   " '2000-01-01T00:00:00+00:00'")
        resp = c.post("/api/v1/auth/email-verification/resend")
        assert resp.status_code == 200, resp.text
        # Segundo reenvio imediato: rate-limit 429 com Retry-After.
        resp2 = c.post("/api/v1/auth/email-verification/resend")
        assert resp2.status_code == 429
        assert resp2.headers.get("Retry-After")
    assert sent["to"] == "dono@exemplo.com"
    assert "/verificar-email?token=" in sent["plain"]


# ------------------------------------------------------------------- backup

def _make_source(tmp_path: Path):
    data = tmp_path / "data"
    storage = data / "storage"
    (storage / "projetos" / "p1").mkdir(parents=True)
    (storage / "projetos" / "p1" / "arquivo.txt").write_text(
        "conteúdo do usuário", encoding="utf-8")
    (storage / "foto.bin").write_bytes(os.urandom(2048))
    db_path = data / "pandora.db"
    conn = sqlite3.connect(str(db_path))
    conn.execute("CREATE TABLE users (id INTEGER PRIMARY KEY, email TEXT)")
    conn.execute("CREATE TABLE projects (id INTEGER PRIMARY KEY, name TEXT)")
    conn.executemany("INSERT INTO users VALUES (?, ?)",
                     [(1, "dono@exemplo.com"), (2, "user@exemplo.com")])
    conn.execute("INSERT INTO projects VALUES (1, 'Projeto')")
    conn.commit()
    conn.close()
    return db_path, storage


@pytest.mark.parametrize("alg", [backup_service.ALG_STDLIB,
                                 backup_service.ALG_AES_GCM])
def test_backup_restore_testado(tmp_path, monkeypatch, alg):
    if alg == backup_service.ALG_AES_GCM and not backup_service._aesgcm_available():
        pytest.skip("cryptography não instalado neste ambiente")
    monkeypatch.setenv("PANDORA_BACKUP_KEY", TEST_KEY_B64)
    db_path, storage = _make_source(tmp_path)
    dest = tmp_path / "fora-da-vm"  # destino separado da origem
    result = backup_service.create_backup(db_path, storage, dest, alg=alg)
    backup_file = Path(result["file"])
    assert backup_file.is_file() and result["alg"] == alg
    assert result["counts"]["users"] == 2
    # Ciphertext não vaza conteúdo.
    assert b"conte" not in backup_file.read_bytes()
    sidecar = json.loads(Path(str(backup_file) + ".manifest.json")
                         .read_text(encoding="utf-8"))
    assert sidecar["ciphertext_sha256"] == result["ciphertext_sha256"]
    assert sidecar["db"]["counts"]["users"] == 2

    verified = backup_service.verify_backup(backup_file)
    assert verified["verified"] is True
    assert verified["integrity"] == "ok"
    assert verified["counts"]["users"] == 2
    assert verified["storage_files"] == 2

    restored = tmp_path / "restore"
    out = backup_service.restore_backup(backup_file, restored)
    assert out["counts"]["projects"] == 1
    assert (restored / "storage" / "projetos" / "p1" / "arquivo.txt"
            ).read_text(encoding="utf-8") == "conteúdo do usuário"
    conn = sqlite3.connect(str(restored / "pandora.db"))
    assert conn.execute("SELECT COUNT(*) FROM users").fetchone()[0] == 2
    conn.close()
    # Restore em pasta não vazia é recusado.
    with pytest.raises(backup_service.BackupError):
        backup_service.restore_backup(backup_file, restored)


@pytest.mark.parametrize("alg", [backup_service.ALG_STDLIB,
                                 backup_service.ALG_AES_GCM])
def test_backup_arquivo_grande_multibloco(tmp_path, monkeypatch, alg):
    if alg == backup_service.ALG_AES_GCM and not backup_service._aesgcm_available():
        pytest.skip("cryptography não instalado neste ambiente")
    monkeypatch.setenv("PANDORA_BACKUP_KEY", TEST_KEY_B64)
    db_path, storage = _make_source(tmp_path)
    big = os.urandom(2_600_000)  # > 2 blocos de 1 MiB já comprimido no tar
    (storage / "grande.bin").write_bytes(big)
    result = backup_service.create_backup(db_path, storage, tmp_path / "d",
                                          alg=alg)
    restored = tmp_path / "r"
    backup_service.restore_backup(Path(result["file"]), restored)
    assert (restored / "storage" / "grande.bin").read_bytes() == big
    # Truncamento é detectado nos dois algoritmos.
    raw = Path(result["file"]).read_bytes()
    truncated = tmp_path / "truncado.enc"
    truncated.write_bytes(raw[:-10])
    with pytest.raises(backup_service.BackupError):
        backup_service.verify_backup(truncated)


def test_backup_adulterado_e_chave_errada(tmp_path, monkeypatch):
    monkeypatch.setenv("PANDORA_BACKUP_KEY", TEST_KEY_B64)
    db_path, storage = _make_source(tmp_path)
    result = backup_service.create_backup(
        db_path, storage, tmp_path / "dest", alg=backup_service.ALG_STDLIB)
    backup_file = Path(result["file"])
    raw = bytearray(backup_file.read_bytes())
    raw[len(raw) // 2] ^= 0xFF
    tampered = tmp_path / "adulterado.enc"
    tampered.write_bytes(bytes(raw))
    with pytest.raises(backup_service.BackupError):
        backup_service.verify_backup(tampered)
    with pytest.raises(backup_service.BackupError):
        backup_service.verify_backup(backup_file, key=b"Z" * 32)
    # Sem chave no ambiente: recusa, não inventa.
    monkeypatch.delenv("PANDORA_BACKUP_KEY")
    with pytest.raises(backup_service.BackupNotConfigured):
        backup_service.create_backup(db_path, storage, tmp_path / "dest2")


def test_backup_retencao(tmp_path, monkeypatch):
    monkeypatch.setenv("PANDORA_BACKUP_KEY", TEST_KEY_B64)
    db_path, storage = _make_source(tmp_path)
    dest = tmp_path / "dest"
    for i in range(4):
        backup_service.create_backup(db_path, storage, dest, retention=2,
                                     alg=backup_service.ALG_STDLIB)
        # Nomes têm resolução de segundo; garante ordenação distinta.
        for f in dest.glob("*.enc"):
            os.utime(f, (time.time() + i, time.time() + i))
        time.sleep(1.05)
    remaining = sorted(p.name for p in dest.glob("*.enc"))
    assert len(remaining) == 2
    assert len(list(dest.glob("*.manifest.json"))) == 2


def test_backup_cli_create_verify_restore(tmp_path, monkeypatch, capsys):
    monkeypatch.setenv("PANDORA_BACKUP_KEY", TEST_KEY_B64)
    db_path, storage = _make_source(tmp_path)
    dest = tmp_path / "dest"
    assert backup_service.main([
        "create", "--db", str(db_path), "--storage", str(storage),
        "--dest", str(dest), "--no-s3"]) == 0
    created = json.loads(capsys.readouterr().out)
    assert created["offsite"] is True
    assert backup_service.main(["verify", created["file"]]) == 0
    assert json.loads(capsys.readouterr().out)["verified"] is True
    assert backup_service.main(
        ["restore", created["file"], "--to", str(tmp_path / "r")]) == 0
    capsys.readouterr()
    assert backup_service.main(["keygen"]) == 0
    assert len(base64.b64decode(capsys.readouterr().out.strip())) == 32


def test_s3_sigv4_upload_lista_retencao(tmp_path):
    calls = []

    def handler(request: httpx.Request) -> httpx.Response:
        calls.append((request.method, str(request.url),
                      request.headers.get("authorization", "")))
        if request.method == "GET":
            body = ("<ListBucketResult>"
                    "<Contents><Key>pandora-astra/pandora-backup-20260103T000000Z.enc</Key></Contents>"
                    "<Contents><Key>pandora-astra/pandora-backup-20260102T000000Z.enc</Key></Contents>"
                    "<Contents><Key>pandora-astra/pandora-backup-20260101T000000Z.enc</Key></Contents>"
                    "</ListBucketResult>")
            return httpx.Response(200, text=body)
        return httpx.Response(200)

    client = httpx.Client(transport=httpx.MockTransport(handler))
    s3 = backup_service.S3Destination(
        "https://s3.example.com", "bucket", "AKID", "segredo",
        client=client)
    f = tmp_path / "pandora-backup-20260103T000000Z.enc"
    f.write_bytes(b"ciphertext")
    assert s3.upload(f) == "pandora-astra/" + f.name
    assert calls[0][0] == "PUT"
    assert calls[0][2].startswith("AWS4-HMAC-SHA256 Credential=AKID/")
    assert len(s3.list_backups()) == 3
    removed = s3.apply_retention(2)
    assert removed == ["pandora-astra/pandora-backup-20260101T000000Z.enc"]
    deletes = [c for c in calls if c[0] == "DELETE"]
    assert len(deletes) == 2  # .enc + manifesto


def test_ps1_existe_e_chama_cli():
    ps1 = (Path(__file__).resolve().parent.parent
           / "infrastructure" / "windows" / "Backup-Pandora.ps1")
    text = ps1.read_text(encoding="utf-8")
    assert "app.services.backup" in text
    assert "restore-test" in text
    assert "PANDORA_BACKUP_KEY" in text
