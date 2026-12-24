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
    try:
        blocked = user["blocked"]
    except Exception:
        blocked = 0
    if blocked and user["role"] != "OWNER":
        raise HTTPException(
            status_code=403,
            detail="Conta bloqueada. Fale com o suporte: usaesuporte@gmail.com.")
    return user


def request_id(request: Request) -> str:
    return getattr(request.state, "request_id", uuid.uuid4().hex[:12])


def workspace_of(user) -> int:
    """Workspace ATIVO do usuário (multi-workspace, seção 43).

    Delega para services.workspaces: projetos/conversas novos nascem no
    workspace ativo persistido; sem preferência, o mais antigo não
    arquivado (comportamento anterior preservado)."""
    from .services.workspaces import active_workspace_id

    return active_workspace_id(user)


def public_user(user) -> dict:
    from .services.quotas import effective_plan_id
    return {
        "id": user["id"],
        "email": user["email"],
        "name": user["name"],
        "role": user["role"],
        "plan_id": effective_plan_id(user),
        "stored_plan_id": user["plan_id"],
        "entitlement": "owner_business" if user["role"] == "OWNER" else "plan",
        "blocked": bool(user["blocked"]) if "blocked" in user.keys() else False,
        "terms_accepted_at": user["terms_accepted_at"] if "terms_accepted_at" in user.keys() else None,
        "bio": user["bio"] if "bio" in user.keys() else "",
        "avatar_url": f"/api/v1/profile/avatar/{user['id']}?v={user['updated_at'] or ''}"
        if "avatar_path" in user.keys() and user["avatar_path"] else None,
        "language": user["language"] if "language" in user.keys() else "pt-BR",
        "theme": user["theme"] if "theme" in user.keys() else "dark",
        "ai_tone": user["ai_tone"] if "ai_tone" in user.keys() else "amigavel",
        "default_mode": user["default_mode"] if "default_mode" in user.keys() else "balanced",
        "created_at": user["created_at"],
    }
