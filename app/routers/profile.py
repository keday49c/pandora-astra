"""Perfil configurável do usuário: dados, avatar, segurança e privacidade."""
from __future__ import annotations

import hashlib
import io
import json
import re
import secrets
import zipfile
from datetime import datetime, timedelta, timezone
from pathlib import Path

from fastapi import (APIRouter, BackgroundTasks, File, HTTPException, Request,
                     Response, UploadFile)
from fastapi.responses import FileResponse
from pydantic import BaseModel, Field

from .. import db
from ..deps import current_user, get_settings, public_user, workspace_of
from ..security import (SESSION_COOKIE, delete_user_sessions, hash_password,
                        now_iso, verify_password)
from ..services import billing as billing_service
from ..services.quotas import ai_used_today, plan_for_user, storage_used_bytes

router = APIRouter(prefix="/api/v1/profile", tags=["profile"])
EMAIL_RE = re.compile(r"^[^@\s]+@[^@\s]+\.[^@\s]+$")
LANGUAGES = {"pt-BR", "en", "es"}
THEMES = {"dark", "light"}
TONES = {"amigavel", "direto", "formal", "criativo", "tecnico"}
MODES = {"flash", "balanced", "pro", "ultra", "auto", "economy"}
IMAGE_TYPES = {
    b"\x89PNG\r\n\x1a\n": ("png", "image/png"),
    b"\xff\xd8\xff": ("jpg", "image/jpeg"),
    b"GIF87a": ("gif", "image/gif"),
    b"GIF89a": ("gif", "image/gif"),
}


def profile_payload(user, request: Request) -> dict:
    plan = plan_for_user(user)
    projects = db.query_one(
        "SELECT COUNT(*) c FROM projects WHERE owner_id=?", (user["id"],))["c"]
    sessions = db.query_all(
        "SELECT created_at,expires_at,token_hash FROM sessions"
        " WHERE user_id=? AND expires_at>? ORDER BY created_at DESC",
        (user["id"], now_iso()))
    current_hash = hashlib.sha256(
        (request.cookies.get(SESSION_COOKIE) or "").encode()).hexdigest()
    return {
        "user": public_user(user),
        "bio": user["bio"] or "",
        "avatar_url": f"/api/v1/profile/avatar/{user['id']}?v={user['updated_at'] or ''}"
        if user["avatar_path"] else None,
        "pending_email": user["pending_email"],
        "language": user["language"] or "pt-BR",
        "theme": user["theme"] or "dark",
        "ai_tone": user["ai_tone"] or "amigavel",
        "default_mode": user["default_mode"] or "balanced",
        "plan": plan,
        "usage": {
            "ai_messages_today": ai_used_today(user["id"]),
            "ai_daily_limit": plan["daily_ai_messages"],
            "projects_used": projects,
            "projects_limit": plan["max_projects"],
            "storage_used_bytes": storage_used_bytes(user["id"]),
            "storage_limit_bytes": plan["storage_bytes"],
        },
        "sessions": [{
            "created_at": s["created_at"], "expires_at": s["expires_at"],
            "current": s["token_hash"] == current_hash,
        } for s in sessions],
        "support_email": "usaesuporte@gmail.com",
    }


@router.get("")
def get_profile(request: Request):
    return profile_payload(current_user(request), request)


class ProfilePatch(BaseModel):
    name: str | None = Field(default=None, min_length=1, max_length=120)
    bio: str | None = Field(default=None, max_length=500)
    language: str | None = None
    theme: str | None = None
    ai_tone: str | None = None
    default_mode: str | None = None


@router.patch("")
def patch_profile(payload: ProfilePatch, request: Request):
    user = current_user(request)
    data = payload.model_dump(exclude_none=True)
    if "name" in data:
        data["name"] = data["name"].strip()
        if not data["name"]:
            raise HTTPException(422, "Nome não pode ficar vazio.")
    if "bio" in data:
        data["bio"] = data["bio"].strip()
    for field, allowed in (("language", LANGUAGES), ("theme", THEMES),
                           ("ai_tone", TONES), ("default_mode", MODES)):
        if field in data and data[field] not in allowed:
            raise HTTPException(422, f"Valor inválido para {field}.")
    if not data:
        raise HTTPException(422, "Nenhuma alteração informada.")
    data["updated_at"] = now_iso()
    assignments = ", ".join(f"{k}=?" for k in data)
    db.execute(f"UPDATE users SET {assignments} WHERE id=?",
               tuple(data.values()) + (user["id"],))
    fresh = db.query_one("SELECT * FROM users WHERE id=?", (user["id"],))
    return profile_payload(fresh, request)


@router.post("/avatar")
async def upload_avatar(request: Request, file: UploadFile = File(...)):
    user = current_user(request)
    settings = get_settings(request)
    content = await file.read(3 * 1024 * 1024 + 1)
    if len(content) > 3 * 1024 * 1024:
        raise HTTPException(422, "Foto acima de 3 MB.")
    detected = None
    for magic, info in IMAGE_TYPES.items():
        if content.startswith(magic):
            detected = info
            break
    if content[:4] == b"RIFF" and content[8:12] == b"WEBP":
        detected = ("webp", "image/webp")
    if not detected:
        raise HTTPException(422, "Envie uma imagem PNG, JPG, GIF ou WebP válida.")
    if b"<script" in content.lower() or b"<?php" in content.lower():
        raise HTTPException(422, "Arquivo de imagem inválido.")
    ext, _ = detected
    relative = Path("avatars") / f"user-{user['id']}.{ext}"
    target = settings.storage_dir / relative
    target.parent.mkdir(parents=True, exist_ok=True)
    if user["avatar_path"] and user["avatar_path"] != str(relative):
        (settings.storage_dir / user["avatar_path"]).unlink(missing_ok=True)
    target.write_bytes(content)
    db.execute("UPDATE users SET avatar_path=?, updated_at=? WHERE id=?",
               (str(relative), now_iso(), user["id"]))
    fresh = db.query_one("SELECT * FROM users WHERE id=?", (user["id"],))
    return profile_payload(fresh, request)


@router.delete("/avatar")
def delete_avatar(request: Request):
    user = current_user(request)
    settings = get_settings(request)
    if user["avatar_path"]:
        (settings.storage_dir / user["avatar_path"]).unlink(missing_ok=True)
    db.execute("UPDATE users SET avatar_path=NULL, updated_at=? WHERE id=?",
               (now_iso(), user["id"]))
    fresh = db.query_one("SELECT * FROM users WHERE id=?", (user["id"],))
    return profile_payload(fresh, request)


@router.get("/avatar/{user_id}")
def get_avatar(user_id: int, request: Request):
    current_user(request)
    user = db.query_one("SELECT avatar_path FROM users WHERE id=?", (user_id,))
    if not user or not user["avatar_path"]:
        raise HTTPException(404, "Sem foto de perfil.")
    path = get_settings(request).storage_dir / user["avatar_path"]
    if not path.is_file():
        raise HTTPException(404, "Foto não encontrada.")
    media = {"png": "image/png", "jpg": "image/jpeg", "gif": "image/gif",
             "webp": "image/webp"}.get(path.suffix.lstrip("."), "application/octet-stream")
    return FileResponse(path, media_type=media,
                        headers={"Cache-Control": "private, max-age=300",
                                 "X-Content-Type-Options": "nosniff",
                                 "Content-Security-Policy": "sandbox"})


class EmailChangeIn(BaseModel):
    new_email: str = Field(max_length=200)
    password: str = Field(min_length=8, max_length=200)


@router.post("/email-change")
def request_email_change(payload: EmailChangeIn, request: Request,
                         background: BackgroundTasks):
    user = current_user(request)
    new_email = payload.new_email.strip().lower()
    if not EMAIL_RE.match(new_email):
        raise HTTPException(422, "E-mail inválido.")
    if new_email == user["email"]:
        raise HTTPException(422, "Este já é o seu e-mail atual.")
    if not verify_password(payload.password, user["password_hash"]):
        raise HTTPException(401, "Senha incorreta.")
    if db.query_one("SELECT id FROM users WHERE email=? AND id<>?",
                    (new_email, user["id"])):
        raise HTTPException(409, "Já existe conta com este e-mail.")
    token = secrets.token_urlsafe(32)
    expires = (datetime.now(timezone.utc) + timedelta(hours=24)).isoformat()
    db.execute(
        "UPDATE users SET pending_email=?, email_change_token_hash=?,"
        " email_change_expires_at=?, updated_at=? WHERE id=?",
        (new_email, hashlib.sha256(token.encode()).hexdigest(), expires,
         now_iso(), user["id"]))
    settings = get_settings(request)
    confirm_url = f"{settings.public_base_url}/confirmar-email?token={token}"

    def _send():
        from ..services.email import EmailError, EmailNotConfigured, send_email
        try:
            send_email(
                settings, new_email, "Pandora Astra — confirme seu novo e-mail",
                "Olá.\n\nConfirme a troca do e-mail da sua conta Pandora Astra "
                f"abrindo este link (vale por 24 horas):\n{confirm_url}\n\n"
                "Se não foi você, ignore. Suporte: usaesuporte@gmail.com",
                f"<div style=\"font-family:Arial,sans-serif\"><h2>Pandora Astra</h2>"
                f"<p>Confirme seu novo e-mail:</p><p><a href=\"{confirm_url}\">"
                "Confirmar troca de e-mail</a></p>"
                "<p>O link vale por 24 horas.</p></div>")
        except (EmailNotConfigured, EmailError):
            pass  # estado pendente fica visível no perfil; nada é fingido

    background.add_task(_send)
    return {"ok": True, "pending_email": new_email,
            "message": "Enviamos um link de confirmação para o novo e-mail. "
                       "A troca só vale depois de confirmar."}


class EmailConfirmIn(BaseModel):
    token: str = Field(min_length=10, max_length=200)


@router.post("/email-change/confirm")
def confirm_email_change(payload: EmailConfirmIn):
    token_hash = hashlib.sha256(payload.token.encode()).hexdigest()
    user = db.query_one(
        "SELECT * FROM users WHERE email_change_token_hash=?"
        " AND email_change_expires_at>? AND pending_email IS NOT NULL",
        (token_hash, now_iso()))
    if not user:
        raise HTTPException(400, "Link inválido ou expirado. Peça a troca novamente no perfil.")
    if db.query_one("SELECT id FROM users WHERE email=? AND id<>?",
                    (user["pending_email"], user["id"])):
        raise HTTPException(409, "Já existe conta com este e-mail.")
    db.execute(
        "UPDATE users SET email=?, pending_email=NULL,"
        " email_change_token_hash=NULL, email_change_expires_at=NULL,"
        " updated_at=? WHERE id=?",
        (user["pending_email"], now_iso(), user["id"]))
    return {"ok": True, "email": user["pending_email"],
            "message": "E-mail confirmado e atualizado."}


class PasswordChangeIn(BaseModel):
    current_password: str = Field(min_length=8, max_length=200)
    new_password: str = Field(min_length=8, max_length=200)


@router.post("/password")
def change_password(payload: PasswordChangeIn, request: Request):
    user = current_user(request)
    if not verify_password(payload.current_password, user["password_hash"]):
        raise HTTPException(401, "Senha atual incorreta.")
    if payload.current_password == payload.new_password:
        raise HTTPException(422, "A nova senha deve ser diferente da atual.")
    db.execute("UPDATE users SET password_hash=?, updated_at=? WHERE id=?",
               (hash_password(payload.new_password), now_iso(), user["id"]))
    # Encerra outras sessões, mantém a atual.
    current_hash = hashlib.sha256(
        (request.cookies.get(SESSION_COOKIE) or "").encode()).hexdigest()
    db.execute("DELETE FROM sessions WHERE user_id=? AND token_hash<>?",
               (user["id"], current_hash))
    return {"ok": True, "message": "Senha alterada. Outras sessões foram encerradas."}


@router.post("/sessions/logout-others")
def logout_others(request: Request):
    user = current_user(request)
    current_hash = hashlib.sha256(
        (request.cookies.get(SESSION_COOKIE) or "").encode()).hexdigest()
    before = db.query_one("SELECT COUNT(*) c FROM sessions WHERE user_id=?",
                          (user["id"],))["c"]
    db.execute("DELETE FROM sessions WHERE user_id=? AND token_hash<>?",
               (user["id"], current_hash))
    after = db.query_one("SELECT COUNT(*) c FROM sessions WHERE user_id=?",
                         (user["id"],))["c"]
    return {"ok": True, "closed": before - after}


@router.post("/sessions/logout-all")
def logout_all(request: Request, response: Response):
    user = current_user(request)
    delete_user_sessions(user["id"])
    response.delete_cookie(SESSION_COOKIE, path="/")
    return {"ok": True, "message": "Você saiu de todos os dispositivos."}


@router.get("/export")
def export_data(request: Request):
    user = current_user(request)
    settings = get_settings(request)
    billing_service.ensure_tables()

    def q(sql, params=(user["id"],)):
        return [dict(r) for r in db.query_all(sql, params)]

    data = {
        "exported_at": now_iso(),
        "profile": {k: user[k] for k in (
            "id", "email", "name", "bio", "role", "plan_id", "language",
            "theme", "ai_tone", "default_mode", "terms_accepted_at",
            "terms_version", "created_at")},
        "projects": q("SELECT * FROM projects WHERE owner_id=?"),
        "project_files": q(
            "SELECT f.* FROM project_files f JOIN projects p ON p.id=f.project_id"
            " WHERE p.owner_id=?"),
        "conversations": q("SELECT * FROM conversations WHERE owner_id=?"),
        "messages": q(
            "SELECT m.* FROM messages m JOIN conversations c ON c.id=m.conversation_id"
            " WHERE c.owner_id=?"),
        "artifacts": q("SELECT * FROM artifacts WHERE owner_id=?"),
        "memories": q("SELECT * FROM memories WHERE owner_id=?"),
        "usage_ledger": q("SELECT * FROM usage_ledger WHERE user_id=?"),
        "jobs": q("SELECT id,kind,status,detail,progress,stage,error,created_at,updated_at"
                  " FROM jobs WHERE user_id=?"),
        "subscriptions": q("SELECT * FROM subscriptions WHERE user_id=?"),
        "support_messages": q("SELECT * FROM support_messages WHERE user_id=?"),
    }
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w", zipfile.ZIP_DEFLATED) as zf:
        zf.writestr("meus-dados.json",
                    json.dumps(data, ensure_ascii=False, indent=2, default=str))
        if user["avatar_path"]:
            avatar = settings.storage_dir / user["avatar_path"]
            if avatar.is_file():
                zf.write(avatar, f"avatar{avatar.suffix}")
        for f in data["project_files"]:
            if f.get("storage_path"):
                path = settings.storage_dir / f["storage_path"]
                if path.is_file():
                    zf.write(path, f"arquivos/projeto-{f['project_id']}/{f['path']}")
    export_dir = settings.storage_dir / "exports"
    export_dir.mkdir(parents=True, exist_ok=True)
    target = export_dir / f"pandora-astra-dados-{user['id']}-{secrets.token_hex(4)}.zip"
    target.write_bytes(buffer.getvalue())
    return FileResponse(target, media_type="application/zip",
                        filename="pandora-astra-meus-dados.zip")


class DeleteAccountIn(BaseModel):
    password: str = Field(min_length=8, max_length=200)
    confirm: str = Field(max_length=50)


@router.post("/delete-account")
def delete_account(payload: DeleteAccountIn, request: Request, response: Response):
    user = current_user(request)
    if payload.confirm.strip().upper() != "EXCLUIR":
        raise HTTPException(422, "Digite EXCLUIR para confirmar.")
    if not verify_password(payload.password, user["password_hash"]):
        raise HTTPException(401, "Senha incorreta.")
    if user["role"] == "OWNER":
        raise HTTPException(
            422, "A conta proprietária não pode ser excluída por aqui. "
                 "Fale com usaesuporte@gmail.com para transferir a propriedade.")
    settings = get_settings(request)
    billing_service.ensure_tables()
    # Arquivos físicos do usuário.
    paths = [r["storage_path"] for r in db.query_all(
        "SELECT f.storage_path FROM project_files f JOIN projects p ON p.id=f.project_id"
        " WHERE p.owner_id=? AND f.storage_path IS NOT NULL", (user["id"],))]
    paths += [r["storage_path"] for r in db.query_all(
        "SELECT storage_path FROM attachments WHERE owner_id=?", (user["id"],))]
    paths += [r["storage_path"] for r in db.query_all(
        "SELECT storage_path FROM project_checkpoints WHERE owner_id=?", (user["id"],))]
    if user["avatar_path"]:
        paths.append(user["avatar_path"])
    for relative in paths:
        (settings.storage_dir / relative).unlink(missing_ok=True)
    uid = user["id"]
    statements = [
        ("DELETE FROM messages WHERE conversation_id IN"
         " (SELECT id FROM conversations WHERE owner_id=?)", (uid,)),
        ("DELETE FROM attachments WHERE owner_id=?", (uid,)),
        ("DELETE FROM conversations WHERE owner_id=?", (uid,)),
        ("DELETE FROM artifact_versions WHERE artifact_id IN"
         " (SELECT id FROM artifacts WHERE owner_id=?)", (uid,)),
        ("DELETE FROM artifacts WHERE owner_id=?", (uid,)),
        ("DELETE FROM automation_runs WHERE owner_id=?", (uid,)),
        ("DELETE FROM automations WHERE owner_id=?", (uid,)),
        ("DELETE FROM project_checkpoints WHERE owner_id=?", (uid,)),
        ("DELETE FROM file_versions WHERE project_id IN"
         " (SELECT id FROM projects WHERE owner_id=?)", (uid,)),
        ("DELETE FROM project_files WHERE project_id IN"
         " (SELECT id FROM projects WHERE owner_id=?)", (uid,)),
        ("DELETE FROM projects WHERE owner_id=?", (uid,)),
        ("DELETE FROM memories WHERE owner_id=?", (uid,)),
        ("DELETE FROM jobs WHERE user_id=?", (uid,)),
        ("DELETE FROM usage_ledger WHERE user_id=?", (uid,)),
        ("DELETE FROM subscriptions WHERE user_id=?", (uid,)),
        ("DELETE FROM billing_intents WHERE user_id=?", (uid,)),
        ("UPDATE support_messages SET user_id=NULL WHERE user_id=?", (uid,)),
        ("DELETE FROM password_reset_tokens WHERE user_id=?", (uid,)),
        ("DELETE FROM sessions WHERE user_id=?", (uid,)),
        ("DELETE FROM workspace_members WHERE user_id=?", (uid,)),
        ("DELETE FROM workspaces WHERE owner_id=?", (uid,)),
        ("DELETE FROM users WHERE id=?", (uid,)),
    ]
    # Tabelas aditivas dos módulos novos (só apaga se existirem).
    for table, column in (
            ("email_verifications", "user_id"), ("user_mfa", "user_id"),
            ("mfa_recovery_codes", "user_id"),
            ("user_active_workspace", "user_id"),
            ("local_ai_endpoints", "user_id"),
            ("extension_invocations", "user_id"),
            ("user_extensions", "user_id"),
            ("notifications", "user_id"),
            ("notification_preferences", "user_id"),
            ("music_tracks", "owner_id"), ("studio3d_scenes", "owner_id"),
            ("collab_invites", "inviter_id"), ("collab_members", "user_id"),
            ("designs", "owner_id"), ("brand_kits", "owner_id")):
        exists = db.query_one(
            "SELECT name FROM sqlite_master WHERE type='table' AND name=?",
            (table,))
        if exists:
            try:
                db.execute(f"DELETE FROM {table} WHERE {column}=?", (uid,))
            except Exception:
                pass
    for sql, params in statements:
        db.execute(sql, params)
    response.delete_cookie(SESSION_COOKIE, path="/")
    return {"ok": True, "message": "Conta e dados excluídos."}
