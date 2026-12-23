"""Dependências compartilhadas e formato de erro padronizado."""
from __future__ import annotations

import uuid

from fastapi import HTTPException, Request

from .config import Settings
from .security import SESSION_COOKIE, user_for_token


def get_settings(request: Request) -> Settings:
    return request.app.state.settings


def current_user(request: Request):
    user = user_for_token(request.cookies.get(SESSION_COOKIE))
    if user is None:
        raise HTTPException(status_code=401, detail="Sessão expirada ou não autenticado.")
    return user


def request_id(request: Request) -> str:
    return getattr(request.state, "request_id", uuid.uuid4().hex[:12])


def workspace_of(user) -> int:
    from . import db

    row = db.query_one(
        "SELECT id FROM workspaces WHERE owner_id = ? ORDER BY id LIMIT 1",
        (user["id"],),
    )
    return int(row["id"])


def public_user(user) -> dict:
    return {
        "id": user["id"],
        "email": user["email"],
        "name": user["name"],
        "role": user["role"],
        "plan_id": user["plan_id"],
        "created_at": user["created_at"],
    }
