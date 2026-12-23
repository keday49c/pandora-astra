"""Conversas persistentes e chat com streaming SSE (Azure OpenAI).

Sem provedor configurado: a mensagem do usuário é salva, o job é marcado
como falho e a API responde 503 com mensagem clara. Nunca há resposta
simulada.
"""
from __future__ import annotations

import json
import re
from pathlib import Path

from fastapi import APIRouter, File, HTTPException, Request, UploadFile
from fastapi.responses import FileResponse, StreamingResponse
from pydantic import BaseModel, Field

from .. import db
from ..deps import current_user, get_settings, workspace_of
from ..security import now_iso
from ..services import ai as ai_service
from ..services import context as context_service
from ..services import jobs as jobs_service
from ..services.quotas import (
    QuotaExceeded,
    check_mode_allowed,
    check_storage_quota,
    record_usage,
    reserve_ai_quota,
)

ATTACHMENT_CONTENT_TYPES = {
    ".txt": "text/plain", ".md": "text/markdown", ".json": "application/json",
    ".csv": "text/csv", ".log": "text/plain", ".png": "image/png",
    ".jpg": "image/jpeg", ".jpeg": "image/jpeg", ".gif": "image/gif",
    ".webp": "image/webp", ".mp3": "audio/mpeg", ".wav": "audio/wav",
    ".ogg": "audio/ogg", ".m4a": "audio/mp4", ".pdf": "application/pdf",
}

router = APIRouter(prefix="/api/v1", tags=["conversations"])

# Anexos do chat (v0.3): tipos seguros; texto é extraído para o contexto,
# imagem/áudio/PDF são armazenados e listados sem fingir análise.
TEXT_ATTACHMENT_EXTENSIONS = {".txt", ".md", ".json", ".csv", ".log"}
BINARY_ATTACHMENT_EXTENSIONS = {
    ".png", ".jpg", ".jpeg", ".gif", ".webp",
    ".mp3", ".wav", ".ogg", ".m4a", ".pdf",
}
ALLOWED_ATTACHMENT_EXTENSIONS = TEXT_ATTACHMENT_EXTENSIONS | BINARY_ATTACHMENT_EXTENSIONS


class ConversationIn(BaseModel):
    title: str = Field(default="Nova conversa", max_length=160)
    project_id: int | None = None
    mode: str | None = None


class ConversationPatch(BaseModel):
    title: str | None = Field(default=None, min_length=1, max_length=160)
    archived: bool | None = None
    mode: str | None = None


class MessageIn(BaseModel):
    content: str = Field(min_length=1, max_length=32000)
    mode: str | None = None


def _mode_or_422(mode: str | None, fallback: str | None = None) -> str:
    try:
        return ai_service.normalize_mode(mode if mode is not None else fallback)
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc


def _own_conversation(request: Request, conversation_id: int):
    user = current_user(request)
    conv = db.query_one(
        "SELECT * FROM conversations WHERE id = ? AND owner_id = ?",
        (conversation_id, user["id"]),
    )
    if conv is None:
        raise HTTPException(status_code=404, detail="Conversa não encontrada.")
    return user, conv


@router.get("/conversations")
def list_conversations(request: Request, q: str | None = None,
                       archived: bool | None = None):
    """Lista conversas; por padrão só as não arquivadas. ``q`` busca em
    título e conteúdo das mensagens; ``archived=true`` lista as arquivadas."""
    user = current_user(request)
    sql = (
        "SELECT c.*, (SELECT COUNT(*) FROM messages m WHERE m.conversation_id = c.id)"
        " AS message_count FROM conversations c WHERE c.owner_id = ?"
    )
    params: list = [user["id"]]
    if archived is None:
        sql += " AND c.archived = 0"
    else:
        sql += " AND c.archived = ?"
        params.append(1 if archived else 0)
    if q:
        sql += (
            " AND (c.title LIKE ? OR EXISTS (SELECT 1 FROM messages m"
            " WHERE m.conversation_id = c.id AND m.content LIKE ?))"
        )
        params.extend([f"%{q}%", f"%{q}%"])
    sql += " ORDER BY c.updated_at DESC"
    rows = db.query_all(sql, tuple(params))
    conversations = []
    for r in rows:
        item = dict(r)
        item["archived"] = bool(item["archived"])
        conversations.append(item)
    return {"conversations": conversations}


@router.post("/conversations", status_code=201)
def create_conversation(payload: ConversationIn, request: Request):
    user = current_user(request)
    if payload.project_id is not None:
        project = db.query_one(
            "SELECT id FROM projects WHERE id = ? AND owner_id = ?",
            (payload.project_id, user["id"]),
        )
        if project is None:
            raise HTTPException(status_code=404, detail="Projeto não encontrado.")
    mode = _mode_or_422(payload.mode)
    now = now_iso()
    conv_id = db.execute(
        "INSERT INTO conversations"
        " (workspace_id, owner_id, project_id, title, mode, created_at, updated_at)"
        " VALUES (?, ?, ?, ?, ?, ?, ?)",
        (workspace_of(user), user["id"], payload.project_id,
         payload.title.strip() or "Nova conversa", mode, now, now),
    )
    conv = db.query_one("SELECT * FROM conversations WHERE id = ?", (conv_id,))
    return {"conversation": _conversation_dict(conv)}


def _conversation_dict(conv) -> dict:
    data = dict(conv)
    data["archived"] = bool(data.get("archived"))
    data.setdefault("mode", ai_service.DEFAULT_MODE)
    return data


@router.get("/conversations/{conversation_id}")
def get_conversation(conversation_id: int, request: Request):
    _, conv = _own_conversation(request, conversation_id)
    messages = db.query_all(
        "SELECT id, role, content, mode, created_at FROM messages"
        " WHERE conversation_id = ? ORDER BY id",
        (conversation_id,),
    )
    attachments = db.query_all(
        "SELECT * FROM attachments WHERE conversation_id = ? ORDER BY id",
        (conversation_id,),
    )
    return {
        "conversation": _conversation_dict(conv),
        "messages": [dict(m) for m in messages],
        "attachments": [_attachment_dict(a) for a in attachments],
    }


@router.patch("/conversations/{conversation_id}")
def patch_conversation(conversation_id: int, payload: ConversationPatch,
                       request: Request):
    _, conv = _own_conversation(request, conversation_id)
    title = payload.title.strip() if payload.title else conv["title"]
    if not title:
        raise HTTPException(status_code=422, detail="Título vazio.")
    archived = conv["archived"] if payload.archived is None else (1 if payload.archived else 0)
    mode = _mode_or_422(payload.mode, conv["mode"]) if payload.mode is not None else conv["mode"]
    db.execute(
        "UPDATE conversations SET title = ?, archived = ?, mode = ?, updated_at = ?"
        " WHERE id = ?",
        (title, archived, mode, now_iso(), conversation_id),
    )
    updated = db.query_one(
        "SELECT * FROM conversations WHERE id = ?", (conversation_id,)
    )
    return {"conversation": _conversation_dict(updated)}


@router.delete("/conversations/{conversation_id}")
def delete_conversation(conversation_id: int, request: Request):
    user, _ = _own_conversation(request, conversation_id)
    settings = get_settings(request)
    for a in db.query_all(
        "SELECT storage_path FROM attachments WHERE conversation_id = ?",
        (conversation_id,),
    ):
        (settings.storage_dir / a["storage_path"]).unlink(missing_ok=True)
    db.execute("DELETE FROM attachments WHERE conversation_id = ?", (conversation_id,))
    db.execute(
        "UPDATE artifacts SET conversation_id = NULL WHERE conversation_id = ?",
        (conversation_id,),
    )
    db.execute("DELETE FROM messages WHERE conversation_id = ?", (conversation_id,))
    db.execute(
        "DELETE FROM conversations WHERE id = ? AND owner_id = ?",
        (conversation_id, user["id"]),
    )
    return {"ok": True}


# ---------------------------------------------------------------------------
# Anexos do chat (v0.3)
# ---------------------------------------------------------------------------

def _attachment_dict(row) -> dict:
    return {
        "id": row["id"],
        "conversation_id": row["conversation_id"],
        "filename": row["filename"],
        "content_type": row["content_type"],
        "size_bytes": row["size_bytes"],
        "has_extracted_text": row["extracted_text"] is not None,
        "extracted_chars": len(row["extracted_text"] or ""),
        "extracted_truncated": bool(row["extracted_truncated"]),
        "consumed_at": row["consumed_at"],
        "created_at": row["created_at"],
    }


@router.post("/conversations/{conversation_id}/attachments", status_code=201)
async def upload_attachment(conversation_id: int, request: Request,
                            file: UploadFile = File(...)):
    user, _ = _own_conversation(request, conversation_id)
    settings = get_settings(request)
    filename = Path(file.filename or "anexo").name
    extension = Path(filename).suffix.lower()
    if extension not in ALLOWED_ATTACHMENT_EXTENSIONS:
        raise HTTPException(
            status_code=422,
            detail=(
                "Tipo de anexo não permitido. Permitidos: "
                + ", ".join(sorted(e.lstrip(".") for e in ALLOWED_ATTACHMENT_EXTENSIONS))
                + "."
            ),
        )
    data = await file.read(settings.max_upload_bytes + 1)
    if len(data) > settings.max_upload_bytes:
        raise HTTPException(
            status_code=413,
            detail=f"Anexo acima do limite de {settings.max_upload_bytes // (1024*1024)} MB.",
        )
    if not data:
        raise HTTPException(status_code=422, detail="Anexo vazio.")
    try:
        check_storage_quota(user, len(data))
    except QuotaExceeded as exc:
        raise HTTPException(status_code=429, detail=exc.message) from exc
    extracted_text = None
    truncated = 0
    if extension in TEXT_ATTACHMENT_EXTENSIONS:
        text = data.decode("utf-8", "replace")
        if len(text) > settings.attachment_text_chars:
            text = text[: settings.attachment_text_chars]
            truncated = 1
        extracted_text = text
    safe_name = re.sub(r"[^A-Za-z0-9._-]+", "-", filename).strip("-") or "anexo"
    now = now_iso()
    attachment_id = db.execute(
        "INSERT INTO attachments"
        " (conversation_id, workspace_id, owner_id, filename, content_type,"
        "  size_bytes, storage_path, extracted_text, extracted_truncated, created_at)"
        " VALUES (?, ?, ?, ?, ?, ?, '', ?, ?, ?)",
        (conversation_id, workspace_of(user), user["id"], filename,
         ATTACHMENT_CONTENT_TYPES.get(extension, "application/octet-stream"),
         len(data),
         extracted_text, truncated, now),
    )
    relative = f"attachments/{conversation_id}/{attachment_id}_{safe_name}"
    target = settings.storage_dir / relative
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_bytes(data)
    db.execute(
        "UPDATE attachments SET storage_path = ? WHERE id = ?",
        (relative, attachment_id),
    )
    row = db.query_one("SELECT * FROM attachments WHERE id = ?", (attachment_id,))
    return {"attachment": _attachment_dict(row)}


@router.get("/conversations/{conversation_id}/attachments")
def list_attachments(conversation_id: int, request: Request):
    _own_conversation(request, conversation_id)
    rows = db.query_all(
        "SELECT * FROM attachments WHERE conversation_id = ? ORDER BY id",
        (conversation_id,),
    )
    return {"attachments": [_attachment_dict(r) for r in rows]}


def _own_attachment(conversation_id: int, attachment_id: int):
    row = db.query_one(
        "SELECT * FROM attachments WHERE id = ? AND conversation_id = ?",
        (attachment_id, conversation_id),
    )
    if row is None:
        raise HTTPException(status_code=404, detail="Anexo não encontrado.")
    return row


@router.get("/conversations/{conversation_id}/attachments/{attachment_id}/download")
def download_attachment(conversation_id: int, attachment_id: int, request: Request):
    _own_conversation(request, conversation_id)
    row = _own_attachment(conversation_id, attachment_id)
    target = get_settings(request).storage_dir / row["storage_path"]
    if not target.is_file():
        raise HTTPException(status_code=410, detail="Anexo não está mais no storage.")
    ext = Path(row["filename"]).suffix.lower()
    return FileResponse(
        target,
        media_type=ATTACHMENT_CONTENT_TYPES.get(ext, "application/octet-stream"),
        filename=row["filename"],
        headers={"X-Content-Type-Options": "nosniff",
                 "Content-Security-Policy": "sandbox"},
    )


@router.delete("/conversations/{conversation_id}/attachments/{attachment_id}")
def delete_attachment(conversation_id: int, attachment_id: int, request: Request):
    _own_conversation(request, conversation_id)
    row = _own_attachment(conversation_id, attachment_id)
    (get_settings(request).storage_dir / row["storage_path"]).unlink(missing_ok=True)
    db.execute("DELETE FROM attachments WHERE id = ?", (attachment_id,))
    return {"ok": True}


def _pending_attachments_context(conversation_id: int) -> tuple[str, list[int]]:
    """Contexto dos anexos ainda não enviados ao modelo, com a origem marcada.

    Texto entra com o conteúdo extraído; imagem/áudio/PDF entram só com
    nome/tipo/tamanho — o provedor atual não recebe o binário, e o modelo
    é avisado disso em vez de fingir análise.
    """
    rows = db.query_all(
        "SELECT * FROM attachments WHERE conversation_id = ? AND consumed_at IS NULL"
        " ORDER BY id",
        (conversation_id,),
    )
    blocks: list[str] = []
    ids: list[int] = []
    for row in rows:
        ids.append(row["id"])
        if row["extracted_text"] is not None:
            note = " (conteúdo truncado)" if row["extracted_truncated"] else ""
            blocks.append(
                f"[Anexo enviado pelo usuário: {row['filename']} "
                f"({row['content_type']}, {row['size_bytes']} bytes){note}]\n"
                f"{row['extracted_text']}"
            )
        else:
            blocks.append(
                f"[Anexo enviado pelo usuário: {row['filename']} "
                f"({row['content_type']}, {row['size_bytes']} bytes) — "
                "o conteúdo binário não foi enviado ao modelo; "
                "não afirme ter analisado este arquivo.]"
            )
    return "\n\n".join(blocks), ids


@router.post("/chat/conversations/{conversation_id}/stream")
async def chat_stream(conversation_id: int, payload: MessageIn, request: Request):
    user, conv = _own_conversation(request, conversation_id)
    settings = get_settings(request)
    workspace_id = workspace_of(user)
    mode = _mode_or_422(payload.mode, conv["mode"])
    try:
        check_mode_allowed(user, mode)
        reserve_ai_quota(settings, user, workspace_id,
                         {"conversation_id": conversation_id,
                          "deployment": settings.azure_deployment, "mode": mode})
    except QuotaExceeded as exc:
        raise HTTPException(status_code=429, detail=exc.message) from exc

    now = now_iso()
    db.execute(
        "INSERT INTO messages (conversation_id, role, content, mode, created_at)"
        " VALUES (?, 'user', ?, ?, ?)",
        (conversation_id, payload.content, mode, now),
    )
    if conv["title"] == "Nova conversa":
        title = payload.content.strip()[:60]
        db.execute(
            "UPDATE conversations SET title = ?, mode = ?, updated_at = ? WHERE id = ?",
            (title, mode, now, conversation_id),
        )
    else:
        db.execute(
            "UPDATE conversations SET mode = ?, updated_at = ? WHERE id = ?",
            (mode, now, conversation_id),
        )

    job_id = jobs_service.create_job(
        user["id"], workspace_id, "ai_chat", detail=f"Conversa {conversation_id}"
    )
    try:
        ai_service.ensure_configured(settings)
    except ai_service.ProviderNotConfigured as exc:
        record_usage(user["id"], workspace_id, "ai_message_refund", -1,
                     {"conversation_id": conversation_id})
        jobs_service.finish_job(job_id, "failed", "IA não configurada")
        raise HTTPException(status_code=503, detail=str(exc)) from exc

    history = [
        {"role": m["role"], "content": m["content"]}
        for m in db.query_all(
            "SELECT role, content FROM messages WHERE conversation_id = ? ORDER BY id",
            (conversation_id,),
        )
    ]
    # Anexos pendentes entram como contexto desta mensagem (origem marcada);
    # a mensagem persistida do usuário permanece o texto original.
    attachment_context, attachment_ids = _pending_attachments_context(conversation_id)
    if attachment_context and history:
        history[-1] = {
            "role": "user",
            "content": f"{history[-1]['content']}\n\n{attachment_context}",
        }
    # Janela de histórico: últimas 40 mensagens e teto de caracteres,
    # para custo previsível (a conversa completa fica salva no banco).
    window: list[dict] = []
    total_chars = 0
    for item in reversed(history[-40:]):
        total_chars += len(item["content"])
        if window and total_chars > 60000:
            break
        window.append(item)
    history = list(reversed(window))
    history.insert(0, {
        "role": "system",
        "content": context_service.build_system_prompt(user["id"], mode),
    })

    async def event_stream():
        yield _sse("response.started",
                   {"conversation_id": conversation_id, "mode": mode})
        parts: list[str] = []
        usage_box: dict = {"usage": None, "reported": False}

        def _on_usage(usage):
            usage_box["usage"] = usage
            usage_box["reported"] = True

        try:
            async for delta in ai_service.stream_chat(
                settings, history, mode=mode, on_usage=_on_usage
            ):
                parts.append(delta)
                yield _sse("response.delta", {"delta": delta})
        except ai_service.ProviderError as exc:
            record_usage(user["id"], workspace_id, "ai_message_refund", -1,
                         {"conversation_id": conversation_id})
            jobs_service.finish_job(job_id, "failed", str(exc)[:300])
            yield _sse("response.failed", {"error": str(exc)})
            return
        answer = "".join(parts)
        usage = usage_box["usage"]
        # Usage real no ledger; sem usage do provedor, null — nunca inventado.
        record_usage(
            user["id"], workspace_id, "ai_usage",
            int(usage["total_tokens"]) if usage and usage.get("total_tokens") else 0,
            {"conversation_id": conversation_id,
             "deployment": settings.azure_deployment, "mode": mode,
             "usage": usage},
        )
        db.execute(
            "INSERT INTO messages (conversation_id, role, content, mode, created_at)"
            " VALUES (?, 'assistant', ?, ?, ?)",
            (conversation_id, answer, mode, now_iso()),
        )
        for attachment_id in attachment_ids:
            db.execute(
                "UPDATE attachments SET consumed_at = ? WHERE id = ?",
                (now_iso(), attachment_id),
            )
        db.execute(
            "UPDATE conversations SET updated_at = ? WHERE id = ?",
            (now_iso(), conversation_id),
        )
        jobs_service.finish_job(job_id, "completed", f"Conversa {conversation_id}")
        yield _sse("response.completed",
                   {"content": answer, "mode": mode, "usage": usage})

    return StreamingResponse(
        event_stream(),
        media_type="text/event-stream",
        headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"},
    )


def _sse(event: str, data: dict) -> str:
    return f"event: {event}\ndata: {json.dumps(data, ensure_ascii=False)}\n\n"
