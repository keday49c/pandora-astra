"""MFA (TOTP) do OWNER + verificação de e-mail do Pandora Astra.

TOTP RFC 6238 só com biblioteca padrão (hmac/hashlib/base64): SHA-1,
6 dígitos, período de 30s — o que Google Authenticator/Authy/1Password
esperam. Janela de ±1 passo para relógio torto e proteção anti-replay:
um passo já aceito nunca é aceito de novo (``last_used_step``).

Segredo em repouso: cifrado com o envelope AEAD de app/services/backup.py
(AES-256-GCM se ``cryptography`` estiver instalado; senão o AEAD stdlib
documentado lá), chave SOMENTE do ambiente ``PANDORA_MFA_ENCRYPTION_KEY``
(com fallback para ``PANDORA_BACKUP_KEY`` — o recomendado é chave própria
e distinta; sem nenhuma das duas, setup/ativação recusam com 503 honesto
via ``MfaNotConfigured``, nunca guardam segredo em claro).

Códigos de recuperação: 10 códigos de alta entropia mostrados UMA vez;
no banco só SHA-256 do código normalizado (entropia alta dispensa KDF
lento), uso único (``used_at``).

Escopo: ativar/desativar/regenerar é só do papel OWNER (regra desta
frente) e exige senha atual + código TOTP/recuperação. A verificação no
login é genérica (``login_requires_mfa``/``assert_login_mfa``) para a
integração exata em app/routers/auth.py documentada no relatório e no
docstring de app/routers/mfa.py.

Verificação de e-mail: token de uso único (no banco só o hash SHA-256,
como o reset de senha), expiração de 24h, reenvio com rate-limit no
banco (mínimo 60s entre envios, máximo 3/hora por usuário), envio pelo
app/services/email.py existente. Marca ``users.email_verified_at`` +
``email_verified_address`` (colunas aditivas criadas aqui, no mesmo
espírito de db._ADDED_COLUMNS, sem editar db.py nesta frente); se o
e-mail da conta mudar depois (fluxo de profile.py), o endereço verificado
não bate mais com o atual e o status volta a "não verificado" sozinho.

As tabelas são criadas de forma idempotente por ``ensure_schema()`` —
a integração pode chamá-la na subida do app, mas toda função pública
daqui já chama, então nada quebra se esquecerem.
"""
from __future__ import annotations

import base64
import hashlib
import hmac
import secrets
import struct
import time
from datetime import datetime, timedelta, timezone
from urllib.parse import quote

from .. import db
from ..security import now_iso, verify_password
from .backup import BackupError, _load_key, seal_bytes, unseal_bytes

ISSUER = "Pandora Astra"
TOTP_PERIOD = 30
TOTP_DIGITS = 6
RECOVERY_CODE_COUNT = 10
EMAIL_TOKEN_TTL_HOURS = 24
EMAIL_RESEND_MIN_INTERVAL_SECONDS = 60
EMAIL_RESEND_MAX_PER_HOUR = 3


class MfaError(Exception):
    pass


class MfaNotConfigured(MfaError):
    pass


class MfaRequired(MfaError):
    """Login de conta com MFA ativo sem código (integração no auth)."""


class MfaInvalid(MfaError):
    pass


class RateLimited(MfaError):
    def __init__(self, message: str, retry_after_seconds: int):
        super().__init__(message)
        self.retry_after_seconds = retry_after_seconds


# --------------------------------------------------------------------------
# Esquema (aditivo e idempotente; db.py não é editado nesta frente)
# --------------------------------------------------------------------------

_SCHEMA = [
    """CREATE TABLE IF NOT EXISTS user_mfa (
        user_id INTEGER PRIMARY KEY REFERENCES users(id),
        secret_enc TEXT,
        pending_secret_enc TEXT,
        enabled INTEGER NOT NULL DEFAULT 0,
        last_used_step INTEGER,
        created_at TEXT NOT NULL,
        enabled_at TEXT
    )""",
    """CREATE TABLE IF NOT EXISTS mfa_recovery_codes (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        user_id INTEGER NOT NULL REFERENCES users(id),
        code_hash TEXT NOT NULL,
        used_at TEXT,
        created_at TEXT NOT NULL
    )""",
    "CREATE INDEX IF NOT EXISTS idx_mfa_recovery_user"
    " ON mfa_recovery_codes(user_id, used_at)",
    """CREATE TABLE IF NOT EXISTS email_verifications (
        token_hash TEXT PRIMARY KEY,
        user_id INTEGER NOT NULL REFERENCES users(id),
        email TEXT NOT NULL,
        expires_at TEXT NOT NULL,
        used_at TEXT,
        created_at TEXT NOT NULL
    )""",
    "CREATE INDEX IF NOT EXISTS idx_email_verif_user"
    " ON email_verifications(user_id, created_at)",
]


def ensure_schema() -> None:
    for statement in _SCHEMA:
        db.execute(statement)
    columns = {row[1] for row in db.query_all("PRAGMA table_info(users)")}
    for name in ("email_verified_at", "email_verified_address"):
        if name not in columns:
            db.execute(f"ALTER TABLE users ADD COLUMN {name} TEXT")


def _encryption_key() -> bytes:
    try:
        return _load_key("PANDORA_MFA_ENCRYPTION_KEY",
                         fallback_env="PANDORA_BACKUP_KEY")
    except BackupError as exc:
        raise MfaNotConfigured(str(exc)) from exc


# --------------------------------------------------------------------------
# TOTP RFC 6238 / HOTP RFC 4226 (stdlib)
# --------------------------------------------------------------------------

def hotp(secret: bytes, counter: int, digits: int = TOTP_DIGITS) -> str:
    digest = hmac.new(secret, struct.pack(">Q", counter),
                      hashlib.sha1).digest()
    offset = digest[-1] & 0x0F
    value = struct.unpack(">I", digest[offset:offset + 4])[0] & 0x7FFFFFFF
    return str(value % (10 ** digits)).zfill(digits)


def totp(secret: bytes, timestamp: float | None = None,
         digits: int = TOTP_DIGITS, period: int = TOTP_PERIOD) -> str:
    step = int((time.time() if timestamp is None else timestamp) // period)
    return hotp(secret, step, digits)


def _matching_step(secret: bytes, code: str,
                   timestamp: float | None = None) -> int | None:
    code = "".join(ch for ch in (code or "") if ch.isdigit())
    if len(code) != TOTP_DIGITS:
        return None
    step = int((time.time() if timestamp is None else timestamp) // TOTP_PERIOD)
    for candidate in (step - 1, step, step + 1):
        if candidate >= 0 and hmac.compare_digest(hotp(secret, candidate), code):
            return candidate
    return None


def _secret_base32(secret: bytes) -> str:
    return base64.b32encode(secret).decode().rstrip("=")


def otpauth_uri(email: str, secret: bytes) -> str:
    label = quote(f"{ISSUER}:{email}")
    return (f"otpauth://totp/{label}?secret={_secret_base32(secret)}"
            f"&issuer={quote(ISSUER)}&algorithm=SHA1"
            f"&digits={TOTP_DIGITS}&period={TOTP_PERIOD}")


# --------------------------------------------------------------------------
# Estado / ativação / desativação (OWNER, senha + código)
# --------------------------------------------------------------------------

def _row(user_id: int):
    ensure_schema()
    return db.query_one("SELECT * FROM user_mfa WHERE user_id = ?", (user_id,))


def mfa_status(user_id: int) -> dict:
    row = _row(user_id)
    remaining = db.query_one(
        "SELECT COUNT(*) AS c FROM mfa_recovery_codes"
        " WHERE user_id = ? AND used_at IS NULL", (user_id,))["c"]
    return {"enabled": bool(row and row["enabled"]),
            "pending_setup": bool(row and row["pending_secret_enc"]
                                  and not row["enabled"]),
            "enabled_at": row["enabled_at"] if row else None,
            "recovery_codes_remaining": int(remaining)}


def _require_owner(user) -> None:
    if user["role"] != "OWNER":
        raise PermissionError("MFA nesta fase é somente para a conta OWNER.")


def _require_password(user, password: str) -> None:
    if not password or not verify_password(password, user["password_hash"]):
        raise MfaInvalid("Senha incorreta.")


def _decrypt_secret(sealed: str, user_id: int) -> bytes:
    try:
        return unseal_bytes(sealed, _encryption_key(),
                            aad=f"mfa-secret:{user_id}".encode())
    except BackupError as exc:
        raise MfaError("segredo MFA ilegível (chave de ambiente trocada?)") from exc


def begin_setup(user, password: str) -> dict:
    """Gera segredo pendente e devolve base32 + otpauth UMA vez.

    Não ativa nada: só ``confirm_enable`` com código válido ativa.
    Chamar de novo substitui o pendente (o anterior morre).
    """
    _require_owner(user)
    _require_password(user, password)
    row = _row(user["id"])
    if row and row["enabled"]:
        raise MfaError("MFA já está ativo; desative antes de reconfigurar.")
    key = _encryption_key()
    secret = secrets.token_bytes(20)
    sealed = seal_bytes(secret, key, aad=f"mfa-secret:{user['id']}".encode())
    if row:
        db.execute("UPDATE user_mfa SET pending_secret_enc = ? WHERE user_id = ?",
                   (sealed, user["id"]))
    else:
        db.execute(
            "INSERT INTO user_mfa (user_id, pending_secret_enc, enabled,"
            " created_at) VALUES (?, ?, 0, ?)",
            (user["id"], sealed, now_iso()))
    return {"secret_base32": _secret_base32(secret),
            "otpauth_uri": otpauth_uri(user["email"], secret),
            "issuer": ISSUER, "digits": TOTP_DIGITS, "period": TOTP_PERIOD}


def _new_recovery_codes(user_id: int) -> list[str]:
    db.execute("DELETE FROM mfa_recovery_codes WHERE user_id = ?", (user_id,))
    alphabet = "ABCDEFGHJKMNPQRSTUVWXYZ23456789"  # sem 0/O/1/I/L
    codes = []
    for _ in range(RECOVERY_CODE_COUNT):
        raw = "".join(secrets.choice(alphabet) for _ in range(16))
        code = "-".join(raw[i:i + 4] for i in range(0, 16, 4))
        codes.append(code)
        db.execute(
            "INSERT INTO mfa_recovery_codes (user_id, code_hash, created_at)"
            " VALUES (?, ?, ?)",
            (user_id, _recovery_hash(code), now_iso()))
    return codes


def _recovery_hash(code: str) -> str:
    normalized = "".join(ch for ch in code.upper() if ch.isalnum())
    return hashlib.sha256(normalized.encode()).hexdigest()


def confirm_enable(user, password: str, code: str) -> dict:
    """Ativa com senha + TOTP do segredo pendente; devolve códigos 1 vez."""
    _require_owner(user)
    _require_password(user, password)
    row = _row(user["id"])
    if not row or not row["pending_secret_enc"]:
        raise MfaError("Nenhuma configuração MFA pendente; comece pelo setup.")
    if row["enabled"]:
        raise MfaError("MFA já está ativo.")
    secret = _decrypt_secret(row["pending_secret_enc"], user["id"])
    step = _matching_step(secret, code)
    if step is None:
        raise MfaInvalid("Código TOTP inválido ou expirado.")
    db.execute(
        "UPDATE user_mfa SET secret_enc = pending_secret_enc,"
        " pending_secret_enc = NULL, enabled = 1, enabled_at = ?,"
        " last_used_step = ? WHERE user_id = ?",
        (now_iso(), step, user["id"]))
    return {"enabled": True, "recovery_codes": _new_recovery_codes(user["id"])}


def _verify_code_against_row(row, user_id: int, code: str) -> bool:
    """TOTP (anti-replay) ou código de recuperação (uso único)."""
    if not row or not row["enabled"] or not row["secret_enc"]:
        return False
    secret = _decrypt_secret(row["secret_enc"], user_id)
    step = _matching_step(secret, code)
    if step is not None:
        last = row["last_used_step"]
        if last is not None and step <= last:
            return False  # replay do mesmo passo (ou anterior)
        db.execute("UPDATE user_mfa SET last_used_step = ? WHERE user_id = ?",
                   (step, user_id))
        return True
    recovery = db.query_one(
        "SELECT id FROM mfa_recovery_codes WHERE user_id = ?"
        " AND code_hash = ? AND used_at IS NULL",
        (user_id, _recovery_hash(code or "")))
    if recovery:
        db.execute("UPDATE mfa_recovery_codes SET used_at = ? WHERE id = ?",
                   (now_iso(), recovery["id"]))
        return True
    return False


def disable(user, password: str, code: str) -> dict:
    _require_owner(user)
    _require_password(user, password)
    row = _row(user["id"])
    if not row or not row["enabled"]:
        raise MfaError("MFA não está ativo.")
    if not _verify_code_against_row(row, user["id"], code):
        raise MfaInvalid("Código inválido.")
    db.execute(
        "UPDATE user_mfa SET secret_enc = NULL, pending_secret_enc = NULL,"
        " enabled = 0, enabled_at = NULL, last_used_step = NULL"
        " WHERE user_id = ?", (user["id"],))
    db.execute("DELETE FROM mfa_recovery_codes WHERE user_id = ?", (user["id"],))
    return {"enabled": False}


def regenerate_recovery_codes(user, password: str, code: str) -> dict:
    _require_owner(user)
    _require_password(user, password)
    row = _row(user["id"])
    if not row or not row["enabled"]:
        raise MfaError("MFA não está ativo.")
    if not _verify_code_against_row(row, user["id"], code):
        raise MfaInvalid("Código inválido.")
    return {"recovery_codes": _new_recovery_codes(user["id"])}


# --------------------------------------------------------------------------
# Integração no login (chamada exata documentada no router/relatório)
# --------------------------------------------------------------------------

def login_requires_mfa(user) -> bool:
    row = _row(user["id"])
    return bool(row and row["enabled"])


def assert_login_mfa(user, code: str | None) -> None:
    """Levanta MfaRequired sem código, MfaInvalid com código errado.

    Sem MFA ativo, passa direto. Aceita TOTP ou código de recuperação.
    """
    row = _row(user["id"])
    if not row or not row["enabled"]:
        return
    if not code:
        raise MfaRequired("Esta conta exige código MFA (authenticator ou "
                          "código de recuperação).")
    if not _verify_code_against_row(row, user["id"], code):
        raise MfaInvalid("Código MFA inválido.")


# --------------------------------------------------------------------------
# Verificação de e-mail
# --------------------------------------------------------------------------

def email_verified(user) -> bool:
    ensure_schema()
    keys = user.keys() if hasattr(user, "keys") else []
    if "email_verified_at" not in keys:
        row = db.query_one(
            "SELECT email, email_verified_at, email_verified_address"
            " FROM users WHERE id = ?", (user["id"],))
        if row is None:
            return False
        return bool(row["email_verified_at"]
                    and row["email_verified_address"] == row["email"])
    return bool(user["email_verified_at"]
                and user["email_verified_address"] == user["email"])


def create_email_verification(user, enforce_rate_limit: bool = True) -> str:
    """Cria token (hash no banco), invalida os anteriores, devolve o token.

    Rate-limit de reenvio no banco: 60s mínimos entre envios e no máximo
    3 por hora por usuário — levanta RateLimited com retry_after.
    """
    ensure_schema()
    now = datetime.now(timezone.utc)
    if enforce_rate_limit:
        recent = db.query_all(
            "SELECT created_at FROM email_verifications WHERE user_id = ?"
            " AND created_at > ? ORDER BY created_at DESC",
            (user["id"], (now - timedelta(hours=1)).isoformat()))
        if len(recent) >= EMAIL_RESEND_MAX_PER_HOUR:
            oldest = datetime.fromisoformat(recent[-1]["created_at"])
            retry = int((oldest + timedelta(hours=1) - now).total_seconds()) + 1
            raise RateLimited("Muitos e-mails de verificação. Aguarde.",
                              max(retry, 1))
        if recent:
            last = datetime.fromisoformat(recent[0]["created_at"])
            elapsed = (now - last).total_seconds()
            if elapsed < EMAIL_RESEND_MIN_INTERVAL_SECONDS:
                raise RateLimited(
                    "Aguarde antes de pedir outro e-mail de verificação.",
                    int(EMAIL_RESEND_MIN_INTERVAL_SECONDS - elapsed) + 1)
    db.execute(
        "UPDATE email_verifications SET used_at = ? WHERE user_id = ?"
        " AND used_at IS NULL", (now_iso(), user["id"]))
    token = secrets.token_urlsafe(32)
    expires = now + timedelta(hours=EMAIL_TOKEN_TTL_HOURS)
    db.execute(
        "INSERT INTO email_verifications"
        " (token_hash, user_id, email, expires_at, used_at, created_at)"
        " VALUES (?, ?, ?, ?, NULL, ?)",
        (hashlib.sha256(token.encode()).hexdigest(), user["id"],
         user["email"], expires.isoformat(), now.isoformat()))
    return token


def send_verification_email(settings, user, token: str) -> str:
    """Envia pelo services.email existente; levanta se não configurado."""
    from .email import send_email

    url = f"{settings.public_base_url}/verificar-email?token={token}"
    plain = (
        f"Olá, {user['name']}.\n\n"
        "Confirme o e-mail da sua conta no Pandora Astra abrindo este "
        f"link (vale por {EMAIL_TOKEN_TTL_HOURS} horas e só funciona "
        f"uma vez):\n{url}\n\n"
        "Se não foi você, ignore este e-mail.\n\n"
        "Pandora Astra — https://astra.lamayoai.com\n")
    html = (
        "<div style=\"font-family:Arial,sans-serif;max-width:520px;margin:auto\">"
        "<h2>Pandora Astra</h2>"
        f"<p>Olá, {user['name']}.</p>"
        "<p>Confirme o e-mail da sua conta no Pandora Astra:</p>"
        f"<p><a href=\"{url}\" style=\"display:inline-block;padding:12px 20px;"
        "background:#8366FF;color:#fff;border-radius:10px;text-decoration:none\">"
        "Confirmar meu e-mail</a></p>"
        f"<p>O link vale por {EMAIL_TOKEN_TTL_HOURS} horas e só funciona "
        "uma vez. Se não foi você, ignore este e-mail.</p>"
        f"<p style=\"color:#666;font-size:12px\">{url}</p></div>")
    return send_email(settings, user["email"],
                      "Pandora Astra — confirme seu e-mail", plain, html)


def verify_email_token(token: str) -> int:
    """Consome o token e marca o e-mail verificado; devolve user_id."""
    ensure_schema()
    if not token:
        raise MfaInvalid("Link de verificação inválido.")
    token_hash = hashlib.sha256(token.encode()).hexdigest()
    row = db.query_one(
        "SELECT * FROM email_verifications WHERE token_hash = ?"
        " AND used_at IS NULL AND expires_at > ?", (token_hash, now_iso()))
    if row is None:
        raise MfaInvalid("Link de verificação inválido, expirado ou já "
                         "utilizado. Peça um novo no perfil.")
    user = db.query_one("SELECT * FROM users WHERE id = ?", (row["user_id"],))
    if user is None or user["email"] != row["email"]:
        raise MfaInvalid("O e-mail da conta mudou; peça um novo link.")
    db.execute(
        "UPDATE email_verifications SET used_at = ? WHERE token_hash = ?",
        (now_iso(), token_hash))
    db.execute(
        "UPDATE email_verifications SET used_at = ? WHERE user_id = ?"
        " AND used_at IS NULL", (now_iso(), row["user_id"]))
    db.execute(
        "UPDATE users SET email_verified_at = ?,"
        " email_verified_address = ? WHERE id = ?",
        (now_iso(), row["email"], row["user_id"]))
    return int(row["user_id"])
