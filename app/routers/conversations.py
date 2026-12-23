"""Conversas persistentes e chat com streaming SSE (Azure OpenAI).

Sem provedor configurado: a mensagem do usuário é salva, o job é marcado
como falho e a API responde 503 com mensagem clara. Nunca há resposta
simulada.
"""
from __future__ import annotations

import json

from fastapi import APIRouter, HTTPException, Request
from fastapi.responses import StreamingResponse
from pydantic import BaseModel, Field

from .. import db
from ..deps import current_user, get_settings, workspace_of
from ..security import now_iso
from ..services import ai as ai_service
from ..services import jobs as jobs_service
from ..services.quotas import QuotaExceeded, check_ai_quota, record_usage

router = APIRouter(prefix="/api/v1", tags=["conversations"])


class ConversationIn(BaseModel):
    title: str = Field(default="Nova conversa", max_length=160)
    project_id: int | None = None


class MessageIn(BaseModel):
    content: str = Field(min_length=1, max_length=32000)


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
def list_conversations(request: Request):
    user = current_user(request)
    rows = db.query_all(
        "SELECT c.*, (SELECT COUNT(*) FROM messages m WHERE m.conversation_id = c.id)"
        " AS message_count FROM conversations c WHERE c.owner_id = ?"
        " ORDER BY c.updated_at DESC",
        (user["id"],),
    )
    return {"conversations": [dict(r) for r in rows]}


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
    now = now_iso()
    conv_id = db.execute(
        "INSERT INTO conversations"
        " (workspace_id, owner_id, project_id, title, created_at, updated_at)"
        " VALUES (?, ?, ?, ?, ?, ?)",
        (workspace_of(user), user["id"], payload.project_id,
         payload.title.strip() or "Nova conversa", now, now),
    )
    conv = db.query_one("SELECT * FROM conversations WHERE id = ?", (conv_id,))
    return {"conversation": dict(conv)}


@router.get("/conversations/{conversation_id}")
def get_conversation(conversation_id: int, request: Request):
    _, conv = _own_conversation(request, conversation_id)
    messages = db.query_all(
        "SELECT id, role, content, created_at FROM messages"
        " WHERE conversation_id = ? ORDER BY id",
        (conversation_id,),
    )
    return {"conversation": dict(conv), "messages": [dict(m) for m in messages]}


@router.delete("/conversations/{conversation_id}")
def delete_conversation(conversation_id: int, request: Request):
    user, _ = _own_conversation(request, conversation_id)
    db.execute("DELETE FROM messages WHERE conversation_id = ?", (conversation_id,))
    db.execute(
        "DELETE FROM conversations WHERE id = ? AND owner_id = ?",
        (conversation_id, user["id"]),
    )
    return {"ok": True}


@router.post("/chat/conversations/{conversation_id}/stream")
async def chat_stream(conversation_id: int, payload: MessageIn, request: Request):
    user, conv = _own_conversation(request, conversation_id)
    settings = get_settings(request)
    workspace_id = workspace_of(user)
    try:
        check_ai_quota(settings, user)
    except QuotaExceeded as exc:
        raise HTTPException(status_code=429, detail=exc.message) from exc

    now = now_iso()
    db.execute(
        "INSERT INTO messages (conversation_id, role, content, created_at)"
        " VALUES (?, 'user', ?, ?)",
        (conversation_id, payload.content, now),
    )
    if conv["title"] == "Nova conversa":
        title = payload.content.strip()[:60]
        db.execute(
            "UPDATE conversations SET title = ?, updated_at = ? WHERE id = ?",
            (title, now, conversation_id),
        )
    else:
        db.execute(
            "UPDATE conversations SET updated_at = ? WHERE id = ?",
            (now, conversation_id),
        )

    job_id = jobs_service.create_job(
        user["id"], workspace_id, "ai_chat", detail=f"Conversa {conversation_id}"
    )
    try:
        ai_service.ensure_configured(settings)
    except ai_service.ProviderNotConfigured as exc:
        jobs_service.finish_job(job_id, "failed", "IA não configurada")
        raise HTTPException(status_code=503, detail=str(exc)) from exc

    history = [
        {"role": m["role"], "content": m["content"]}
        for m in db.query_all(
            "SELECT role, content FROM messages WHERE conversation_id = ? ORDER BY id",
            (conversation_id,),
        )
    ]
    record_usage(user["id"], workspace_id, "ai_message", 1,
                 {"conversation_id": conversation_id,
                  "deployment": settings.azure_deployment})

    async def event_stream():
        yield _sse("response.started", {"conversation_id": conversation_id})
        parts: list[str] = []
        try:
            async for delta in ai_service.stream_chat(settings, history):
                parts.append(delta)
                yield _sse("response.delta", {"delta": delta})
        except ai_service.ProviderError as exc:
            record_usage(user["id"], workspace_id, "ai_message_refund", -1,
                         {"conversation_id": conversation_id})
            jobs_service.finish_job(job_id, "failed", str(exc)[:300])
            yield _sse("response.failed", {"error": str(exc)})
            return
        answer = "".join(parts)
        db.execute(
            "INSERT INTO messages (conversation_id, role, content, created_at)"
            " VALUES (?, 'assistant', ?, ?)",
            (conversation_id, answer, now_iso()),
        )
        db.execute(
            "UPDATE conversations SET updated_at = ? WHERE id = ?",
            (now_iso(), conversation_id),
        )
        jobs_service.finish_job(job_id, "completed", f"Conversa {conversation_id}")
        yield _sse("response.completed", {"content": answer})

    return StreamingResponse(
        event_stream(),
        media_type="text/event-stream",
        headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"},
    )


def _sse(event: str, data: dict) -> str:
    return f"event: {event}\ndata: {json.dumps(data, ensure_ascii=False)}\n\n"
