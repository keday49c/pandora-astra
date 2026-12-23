"""Cadastro, login, logout. Primeiro cadastro = OWNER com workspace próprio."""
from __future__ import annotations

import re

from fastapi import APIRouter, HTTPException, Request, Response
from pydantic import BaseModel, Field

from .. import db
from ..deps import current_user, get_settings, public_user, workspace_of
from ..security import (
    SESSION_COOKIE,
    create_session,
    delete_session,
    hash_password,
    now_iso,
    verify_password,
)

router = APIRouter(prefix="/api/v1/auth", tags=["auth"])
EMAIL_RE = re.compile(r"^[^@\s]+@[^@\s]+\.[^@\s]+$")


class RegisterIn(BaseModel):
    name: str = Field(min_length=1, max_length=120)
    email: str = Field(max_length=200)
    password: str = Field(min_length=8, max_length=200)


class LoginIn(BaseModel):
    email: str = Field(max_length=200)
    password: str = Field(max_length=200)


def _set_cookie(response: Response, request: Request, token: str) -> None:
    settings = get_settings(request)
    response.set_cookie(
        SESSION_COOKIE,
        token,
        max_age=settings.session_ttl_hours * 3600,
        httponly=True,
        samesite="lax",
        secure=settings.cookie_secure,
        path="/",
    )


@router.post("/register", status_code=201)
def register(payload: RegisterIn, request: Request, response: Response):
    email = payload.email.strip().lower()
    if not EMAIL_RE.match(email):
        raise HTTPException(status_code=422, detail="E-mail inválido.")
    if db.query_one("SELECT id FROM users WHERE email = ?", (email,)):
        raise HTTPException(status_code=409, detail="Já existe conta com este e-mail.")
    is_first = db.query_one("SELECT COUNT(*) AS c FROM users")["c"] == 0
    role = "OWNER" if is_first else "USER"
    now = now_iso()
    user_id = db.execute(
        "INSERT INTO users (email, name, password_hash, role, plan_id, created_at)"
        " VALUES (?, ?, ?, ?, 'starter', ?)",
        (email, payload.name.strip(), hash_password(payload.password), role, now),
    )
    workspace_id = db.execute(
        "INSERT INTO workspaces (owner_id, name, created_at) VALUES (?, ?, ?)",
        (user_id, f"Workspace de {payload.name.strip()}", now),
    )
    db.execute(
        "INSERT INTO workspace_members (workspace_id, user_id, role) VALUES (?, ?, 'OWNER')",
        (workspace_id, user_id),
    )
    token = create_session(user_id, get_settings(request).session_ttl_hours)
    _set_cookie(response, request, token)
    user = db.query_one("SELECT * FROM users WHERE id = ?", (user_id,))
    return {"user": public_user(user), "workspace_id": workspace_id}


@router.post("/login")
def login(payload: LoginIn, request: Request, response: Response):
    user = db.query_one(
        "SELECT * FROM users WHERE email = ?", (payload.email.strip().lower(),)
    )
    if user is None or not verify_password(payload.password, user["password_hash"]):
        raise HTTPException(status_code=401, detail="E-mail ou senha incorretos.")
    token = create_session(user["id"], get_settings(request).session_ttl_hours)
    _set_cookie(response, request, token)
    return {"user": public_user(user), "workspace_id": workspace_of(user)}


@router.post("/logout")
def logout(request: Request, response: Response):
    delete_session(request.cookies.get(SESSION_COOKIE))
    response.delete_cookie(SESSION_COOKIE, path="/")
    return {"ok": True}


@router.get("/me")
def me(request: Request):
    user = current_user(request)
    workspace = db.query_one(
        "SELECT * FROM workspaces WHERE id = ?", (workspace_of(user),)
    )
    return {
        "user": public_user(user),
        "workspace": {"id": workspace["id"], "name": workspace["name"]},
    }
