"""Extensões declarativas (seção 59).

Integração (outra frente): ``app.include_router(extensions.router)``.
Cota diária de chamadas de ferramenta (kind ``extension_tool``)
reservada antes e reembolsada em falha.
"""
from __future__ import annotations

from typing import Any

from fastapi import APIRouter, HTTPException, Request
from pydantic import BaseModel, Field

from ..deps import current_user, get_settings, workspace_of
from ..services import extensions as svc
from ..services.quotas import QuotaExceeded, record_usage, reserve_daily_kind

router = APIRouter(prefix="/api/v1/extensions", tags=["extensions"])


class InstallIn(BaseModel):
    manifest: dict[str, Any]
    granted_permissions: list[str] = Field(default_factory=list, max_length=10)
    approved_webhook_hosts: list[str] = Field(default_factory=list,
                                              max_length=20)


class EnabledIn(BaseModel):
    enabled: bool


class GrantsIn(BaseModel):
    granted_permissions: list[str] = Field(default_factory=list, max_length=10)
    approved_webhook_hosts: list[str] = Field(default_factory=list,
                                              max_length=20)


class RenderIn(BaseModel):
    variables: dict[str, Any] = Field(default_factory=dict)


class CallIn(BaseModel):
    input: Any = None


def _call(fn, *args, **kwargs):
    try:
        return fn(*args, **kwargs)
    except svc.ExtensionError as exc:
        raise HTTPException(status_code=exc.status, detail=exc.message) from exc


@router.get("")
def list_extensions(request: Request):
    user = current_user(request)
    return _call(svc.list_extensions, user)


@router.get("/example")
def example_manifest(request: Request):
    current_user(request)
    return {"manifest": svc.EXAMPLE_MANIFEST,
            "permissions_catalog": [
                {"id": pid, "description": desc}
                for pid, desc in svc.PERMISSIONS.items()],
            "app_version": svc.APP_VERSION}


@router.post("/validate")
def validate_manifest(payload: InstallIn, request: Request):
    """Confere manifesto/compatibilidade sem instalar."""
    current_user(request)
    manifest = _call(svc.validate_manifest, payload.manifest)
    return {"valid": True, "manifest": manifest}


@router.post("", status_code=201)
def install(payload: InstallIn, request: Request):
    user = current_user(request)
    extension = _call(svc.install, user, payload.manifest,
                      payload.granted_permissions,
                      payload.approved_webhook_hosts)
    return {"extension": extension}


@router.patch("/{extension_id}")
def set_enabled(extension_id: int, payload: EnabledIn, request: Request):
    user = current_user(request)
    extension = _call(svc.set_enabled, user, extension_id, payload.enabled)
    return {"extension": extension}


@router.put("/{extension_id}/grants")
def update_grants(extension_id: int, payload: GrantsIn, request: Request):
    user = current_user(request)
    extension = _call(svc.update_grants, user, extension_id,
                      payload.granted_permissions,
                      payload.approved_webhook_hosts)
    return {"extension": extension}


@router.delete("/{extension_id}")
def remove(extension_id: int, request: Request):
    user = current_user(request)
    return _call(svc.remove, user, extension_id)


@router.post("/{extension_id}/prompts/{template_id}/render")
def render_prompt(extension_id: int, template_id: str, payload: RenderIn,
                  request: Request):
    user = current_user(request)
    return _call(svc.render_prompt, user, extension_id, template_id,
                 payload.variables)


@router.post("/{extension_id}/tools/{tool_id}/call")
def call_tool(extension_id: int, tool_id: str, payload: CallIn,
              request: Request):
    user = current_user(request)
    settings = get_settings(request)
    try:
        reserve_daily_kind(settings, user, workspace_of(user),
                           "extension_tool", "chamadas de ferramenta de extensão",
                           {"extension_id": extension_id, "tool_id": tool_id})
    except QuotaExceeded as exc:
        raise HTTPException(status_code=429, detail=exc.message) from exc
    try:
        return svc.call_tool(user, extension_id, tool_id, payload.input)
    except svc.ExtensionError as exc:
        record_usage(user["id"], workspace_of(user),
                     "extension_tool_refund", -1,
                     {"extension_id": extension_id, "tool_id": tool_id,
                      "reason": "call_failed"})
        raise HTTPException(status_code=exc.status,
                            detail=exc.message) from exc
