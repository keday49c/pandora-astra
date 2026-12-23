"""Senhas (PBKDF2-HMAC-SHA256 via hashlib) e sessões opacas no banco."""
from __future__ import annotations

import hashlib
import hmac
import secrets
from datetime import datetime, timedelta, timezone

from . import db

PBKDF2_ITERATIONS = 600_000
SESSION_COOKIE = "pandora_session"


def now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


def hash_password(password: str) -> str:
    salt = secrets.token_bytes(16)
    digest = hashlib.pbkdf2_hmac("sha256", password.encode(), salt, PBKDF2_ITERATIONS)
    return f"pbkdf2_sha256${PBKDF2_ITERATIONS}${salt.hex()}${digest.hex()}"


def verify_password(password: str, stored: str) -> bool:
    try:
        algo, iterations, salt_hex, digest_hex = stored.split("$")
        if algo != "pbkdf2_sha256":
            return False
        digest = hashlib.pbkdf2_hmac(
            "sha256", password.encode(), bytes.fromhex(salt_hex), int(iterations)
        )
        return hmac.compare_digest(digest.hex(), digest_hex)
    except (ValueError, TypeError):
        return False


def _token_hash(token: str) -> str:
    return hashlib.sha256(token.encode()).hexdigest()


def create_session(user_id: int, ttl_hours: int) -> str:
    token = secrets.token_urlsafe(48)
    expires = datetime.now(timezone.utc) + timedelta(hours=ttl_hours)
    db.execute(
        "INSERT INTO sessions (token_hash, user_id, expires_at, created_at)"
        " VALUES (?, ?, ?, ?)",
        (_token_hash(token), user_id, expires.isoformat(), now_iso()),
    )
    return token


def user_for_token(token: str | None):
    if not token:
        return None
    row = db.query_one(
        "SELECT u.* FROM sessions s JOIN users u ON u.id = s.user_id"
        " WHERE s.token_hash = ? AND s.expires_at > ?",
        (_token_hash(token), now_iso()),
    )
    return row


def delete_session(token: str | None) -> None:
    if token:
        db.execute("DELETE FROM sessions WHERE token_hash = ?", (_token_hash(token),))


RESET_TOKEN_TTL_MINUTES = 60


def create_password_reset_token(user_id: int, ttl_minutes: int = RESET_TOKEN_TTL_MINUTES) -> str:
    """Gera token de redefinição de uso único; no banco fica só o hash SHA-256."""
    token = secrets.token_urlsafe(32)
    expires = datetime.now(timezone.utc) + timedelta(minutes=ttl_minutes)
    db.execute(
        "INSERT INTO password_reset_tokens (token_hash, user_id, expires_at, used_at, created_at)"
        " VALUES (?, ?, ?, NULL, ?)",
        (_token_hash(token), user_id, expires.isoformat(), now_iso()),
    )
    return token


def password_reset_user(token: str | None):
    """Usuário dono de um token válido (não usado, não expirado), ou None."""
    if not token:
        return None
    return db.query_one(
        "SELECT u.* FROM password_reset_tokens r JOIN users u ON u.id = r.user_id"
        " WHERE r.token_hash = ? AND r.used_at IS NULL AND r.expires_at > ?",
        (_token_hash(token), now_iso()),
    )


def consume_password_reset_token(token: str) -> None:
    db.execute(
        "UPDATE password_reset_tokens SET used_at = ? WHERE token_hash = ?",
        (now_iso(), _token_hash(token)),
    )


def delete_user_sessions(user_id: int) -> None:
    db.execute("DELETE FROM sessions WHERE user_id = ?", (user_id,))
