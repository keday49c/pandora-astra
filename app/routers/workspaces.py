"""Multi-workspace (seção 43) + busca da command palette (seção 50).

Integração (outra frente): ``app.include_router(workspaces.router)``.
O workspace ativo fica persistido por usuário; para projetos/conversas
novos nascerem nele, a integração deve trocar ``deps.workspace_of(user)``
por ``services.workspaces.active_workspace_id(user)`` (ou fazer
``workspace_of`` delegar para cá).
"""
from __future__ import annotations

from fastapi import APIRouter, HTTPException, Request
from pydantic import BaseModel, Field

from ..deps import current_user
from ..services import workspaces as svc

router = APIRouter(prefix="/api/v1/workspaces", tags=["workspaces"])


class WorkspaceIn(BaseModel):
    name: str = Field(min_length=1, max_length=120)
    description: str = Field(default="", max_length=300)
    color: str = Field(default="", max_length=16)
    switch: bool = True


class WorkspacePatch(BaseModel):
    name: str | None = Field(default=None, min_length=1, max_length=120)
    description: str | None = Field(default=None, max_length=300)
    color: str | None = Field(default=None, max_length=16)


class MoveProjectIn(BaseModel):
    project_id: int


def _call(fn, *args, **kwargs):
    try:
        return fn(*args, **kwargs)
    except svc.WorkspaceError as exc:
        raise HTTPException(status_code=exc.status, detail=exc.message) from exc


@router.get("")
def list_workspaces(request: Request, include_archived: bool = False):
    user = current_user(request)
    return _call(svc.list_workspaces, user, include_archived)


@router.post("", status_code=201)
def create_workspace(payload: WorkspaceIn, request: Request):
    user = current_user(request)
    workspace = _call(svc.create_workspace, user, payload.name,
                      payload.description, payload.color, payload.switch)
    return {"workspace": workspace}


@router.get("/active")
def active_workspace(request: Request):
    user = current_user(request)
    listing = _call(svc.list_workspaces, user, False)
    active = next((w for w in listing["workspaces"] if w["is_active"]), None)
    return {"workspace": active,
            "active_workspace_id": listing["active_workspace_id"]}


@router.get("/search")
def search(request: Request, q: str = "", limit: int = 10):
    """Projetos/conversas/workspaces do usuário para a command palette."""
    user = current_user(request)
    return _call(svc.search, user, q, limit)


@router.patch("/{workspace_id}")
def update_workspace(workspace_id: int, payload: WorkspacePatch,
                     request: Request):
    user = current_user(request)
    workspace = _call(svc.update_workspace, user, workspace_id,
                      payload.name, payload.description, payload.color)
    return {"workspace": workspace}


@router.post("/{workspace_id}/switch")
def switch_workspace(workspace_id: int, request: Request):
    user = current_user(request)
    workspace = _call(svc.switch_workspace, user, workspace_id)
    return {"workspace": workspace, "active_workspace_id": workspace_id}


@router.post("/{workspace_id}/archive")
def archive_workspace(workspace_id: int, request: Request):
    user = current_user(request)
    return _call(svc.archive_workspace, user, workspace_id)


@router.post("/{workspace_id}/unarchive")
def unarchive_workspace(workspace_id: int, request: Request):
    user = current_user(request)
    workspace = _call(svc.unarchive_workspace, user, workspace_id)
    return {"workspace": workspace}


@router.get("/{workspace_id}/projects")
def workspace_projects(workspace_id: int, request: Request):
    user = current_user(request)
    return {"projects": _call(svc.projects_of, user, workspace_id),
            "workspace_id": workspace_id}


@router.post("/{workspace_id}/projects")
def move_project(workspace_id: int, payload: MoveProjectIn, request: Request):
    user = current_user(request)
    return _call(svc.move_project, user, workspace_id, payload.project_id)
