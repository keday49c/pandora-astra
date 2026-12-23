"""IA local (seção 52): cadastro/teste/modelos/chat do endpoint do usuário.

Integração (outra frente): ``app.include_router(local_ai.router)``.
Chave opcional do servidor local: header ``X-Local-AI-Key`` por
requisição, nunca armazenada. Cota diária por plano (kind ``local_ai``)
reservada antes do chat e reembolsada em falha.
"""
from __future__ import annotations

from fastapi import APIRouter, HTTPException, Request
from pydantic import BaseModel, Field

from ..deps import current_user, get_settings, workspace_of
from ..services import local_ai as svc
from ..services.quotas import QuotaExceeded, record_usage, reserve_daily_kind

router = APIRouter(prefix="/api/v1/local-ai", tags=["local-ai"])


class EndpointIn(BaseModel):
    name: str = Field(min_length=1, max_length=80)
    base_url: str = Field(min_length=1, max_length=300)
    default_model: str = Field(default="", max_length=200)
    make_default: bool = False


class EndpointPatch(BaseModel):
    name: str | None = Field(default=None, min_length=1, max_length=80)
    base_url: str | None = Field(default=None, max_length=300)
    default_model: str | None = Field(default=None, max_length=200)
    make_default: bool = False


class ChatMessage(BaseModel):
    role: str = Field(max_length=20)
    content: str = Field(min_length=1, max_length=32000)


class ChatIn(BaseModel):
    model: str | None = Field(default=None, max_length=200)
    messages: list[ChatMessage] = Field(min_length=1, max_length=50)
    temperature: float | None = Field(default=None, ge=0, le=2)


def _call(fn, *args, **kwargs):
    try:
        return fn(*args, **kwargs)
    except svc.LocalAIError as exc:
        raise HTTPException(status_code=exc.status, detail=exc.message) from exc


def _api_key(request: Request) -> str | None:
    key = request.headers.get("x-local-ai-key", "").strip()
    return key[:500] or None


@router.get("")
def list_endpoints(request: Request):
    user = current_user(request)
    return _call(svc.list_endpoints, user)


@router.get("/policy")
def privacy_policy(request: Request):
    current_user(request)
    return {"privacy": svc.PRIVACY_POLICY}


@router.post("/endpoints", status_code=201)
def create_endpoint(payload: EndpointIn, request: Request):
    user = current_user(request)
    endpoint = _call(svc.create_endpoint, user, payload.name,
                     payload.base_url, payload.default_model,
                     payload.make_default)
    return {"endpoint": endpoint}


@router.patch("/endpoints/{endpoint_id}")
def update_endpoint(endpoint_id: int, payload: EndpointPatch, request: Request):
    user = current_user(request)
    endpoint = _call(svc.update_endpoint, user, endpoint_id, payload.name,
                     payload.base_url, payload.default_model,
                     payload.make_default)
    return {"endpoint": endpoint}


@router.delete("/endpoints/{endpoint_id}")
def delete_endpoint(endpoint_id: int, request: Request):
    user = current_user(request)
    return _call(svc.delete_endpoint, user, endpoint_id)


@router.post("/endpoints/{endpoint_id}/test")
def test_connection(endpoint_id: int, request: Request):
    user = current_user(request)
    return _call(svc.test_connection, user, endpoint_id, _api_key(request))


@router.get("/endpoints/{endpoint_id}/models")
def list_models(endpoint_id: int, request: Request):
    user = current_user(request)
    return _call(svc.list_models, user, endpoint_id, _api_key(request))


@router.post("/endpoints/{endpoint_id}/chat")
def chat(endpoint_id: int, payload: ChatIn, request: Request):
    user = current_user(request)
    settings = get_settings(request)
    try:
        reserve_daily_kind(settings, user, workspace_of(user),
                           "local_ai", "mensagens de IA local",
                           {"endpoint_id": endpoint_id})
    except QuotaExceeded as exc:
        raise HTTPException(status_code=429, detail=exc.message) from exc
    try:
        return svc.chat(user, endpoint_id, payload.model,
                        [m.model_dump() for m in payload.messages],
                        _api_key(request), payload.temperature)
    except svc.LocalAIError as exc:
        record_usage(user["id"], workspace_of(user), "local_ai_refund", -1,
                     {"endpoint_id": endpoint_id, "reason": "chat_failed"})
        raise HTTPException(status_code=exc.status,
                            detail=exc.message) from exc
