"""Memória inicial (v0.3): itens criados pelo usuário, nunca automáticos.

Memórias habilitadas entram no system prompt (teto em services/context.py);
o usuário pode desativar (toggle/PATCH) ou excluir a qualquer momento.
"""
from __future__ import annotations

from fastapi import APIRouter, HTTPException, Request
from pydantic import BaseModel, Field

from .. import db
from ..deps import current_user, workspace_of
from ..security import now_iso

router = APIRouter(prefix="/api/v1/memories", tags=["memories"])


class MemoryIn(BaseModel):
    content: str = Field(min_length=1, max_length=2000)
    enabled: bool = True


class MemoryUpdate(BaseModel):
    content: str | None = Field(default=None, min_length=1, max_length=2000)
    enabled: bool | None = None


def _own_memory(request: Request, memory_id: int):
    user = current_user(request)
    memory = db.query_one(
        "SELECT * FROM memories WHERE id = ? AND owner_id = ?",
        (memory_id, user["id"]),
    )
    if memory is None:
        raise HTTPException(status_code=404, detail="Memória não encontrada.")
    return user, memory


def _memory_dict(memory) -> dict:
    return {
        "id": memory["id"],
        "content": memory["content"],
        "enabled": bool(memory["enabled"]),
        "created_at": memory["created_at"],
        "updated_at": memory["updated_at"],
    }


@router.get("")
def list_memories(request: Request):
    user = current_user(request)
    rows = db.query_all(
        "SELECT * FROM memories WHERE owner_id = ? ORDER BY updated_at DESC, id DESC",
        (user["id"],),
    )
    return {"memories": [_memory_dict(r) for r in rows]}


@router.post("", status_code=201)
def create_memory(payload: MemoryIn, request: Request):
    user = current_user(request)
    content = payload.content.strip()
    if not content:
        raise HTTPException(status_code=422, detail="Memória vazia.")
    now = now_iso()
    memory_id = db.execute(
        "INSERT INTO memories (workspace_id, owner_id, content, enabled, created_at, updated_at)"
        " VALUES (?, ?, ?, ?, ?, ?)",
        (workspace_of(user), user["id"], content, 1 if payload.enabled else 0, now, now),
    )
    memory = db.query_one("SELECT * FROM memories WHERE id = ?", (memory_id,))
    return {"memory": _memory_dict(memory)}


@router.get("/{memory_id}")
def get_memory(memory_id: int, request: Request):
    _, memory = _own_memory(request, memory_id)
    return {"memory": _memory_dict(memory)}


@router.patch("/{memory_id}")
def update_memory(memory_id: int, payload: MemoryUpdate, request: Request):
    user, memory = _own_memory(request, memory_id)
    content = payload.content.strip() if payload.content else memory["content"]
    if not content:
        raise HTTPException(status_code=422, detail="Memória vazia.")
    enabled = memory["enabled"] if payload.enabled is None else (1 if payload.enabled else 0)
    db.execute(
        "UPDATE memories SET content = ?, enabled = ?, updated_at = ?"
        " WHERE id = ? AND owner_id = ?",
        (content, enabled, now_iso(), memory_id, user["id"]),
    )
    updated = db.query_one("SELECT * FROM memories WHERE id = ?", (memory_id,))
    return {"memory": _memory_dict(updated)}


@router.post("/{memory_id}/toggle")
def toggle_memory(memory_id: int, request: Request):
    user, memory = _own_memory(request, memory_id)
    db.execute(
        "UPDATE memories SET enabled = ?, updated_at = ? WHERE id = ? AND owner_id = ?",
        (0 if memory["enabled"] else 1, now_iso(), memory_id, user["id"]),
    )
    updated = db.query_one("SELECT * FROM memories WHERE id = ?", (memory_id,))
    return {"memory": _memory_dict(updated)}


@router.delete("/{memory_id}")
def delete_memory(memory_id: int, request: Request):
    user, _ = _own_memory(request, memory_id)
    db.execute(
        "DELETE FROM memories WHERE id = ? AND owner_id = ?",
        (memory_id, user["id"]),
    )
    return {"ok": True}
