"""Notificações no produto (seção 60): listar, ler, arquivar, preferências.

Eventos reais (job concluído/falha, assinatura) são criados pelos
helpers de ``services.notifications`` a partir de quem conclui o fato;
o POST aqui cria notificação para a própria conta (lembrete/info),
com teto diário anti-spam.
"""
from __future__ import annotations

from fastapi import APIRouter, HTTPException, Request
from pydantic import BaseModel, Field

from ..deps import current_user
from ..services import notifications as svc

router = APIRouter(prefix="/api/v1/notifications", tags=["notifications"])


class NotificationIn(BaseModel):
    type: str = Field(default="info", max_length=30)
    title: str = Field(min_length=1, max_length=200)
    body: str = Field(default="", max_length=2000)
    link: str | None = Field(default=None, max_length=500)


class PreferencesIn(BaseModel):
    jobs: bool | None = None
    subscription: bool | None = None
    system: bool | None = None


@router.get("")
def list_notifications(request: Request, status: str = "active",
                       limit: int = 50):
    user = current_user(request)
    try:
        items = svc.list_notifications(user["id"], status, limit)
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    return {"notifications": items,
            "unread_count": svc.unread_count(user["id"])}


@router.get("/unread-count")
def unread_count(request: Request):
    user = current_user(request)
    return {"unread_count": svc.unread_count(user["id"])}


@router.get("/preferences")
def get_preferences(request: Request):
    user = current_user(request)
    return {"preferences": svc.preferences(user["id"])}


@router.put("/preferences")
def put_preferences(payload: PreferencesIn, request: Request):
    user = current_user(request)
    return {"preferences": svc.set_preferences(
        user["id"], jobs=payload.jobs,
        subscription=payload.subscription, system=payload.system)}


@router.post("", status_code=201)
def create_notification(payload: NotificationIn, request: Request):
    user = current_user(request)
    if payload.type not in svc.ALLOWED_TYPES:
        raise HTTPException(
            status_code=422,
            detail=f"type inválido. Use um de: {', '.join(svc.ALLOWED_TYPES)}.")
    if svc.manual_created_today(user["id"]) >= svc.MAX_MANUAL_PER_DAY:
        raise HTTPException(
            status_code=429,
            detail=f"Limite diário de notificações atingido "
                   f"({svc.MAX_MANUAL_PER_DAY}/dia).")
    created = svc.create_notification(
        user["id"], payload.type, payload.title, payload.body,
        link=payload.link)
    if created is None:
        return {"notification": None, "skipped": True,
                "reason": "Categoria desligada nas suas preferências."}
    return {"notification": created, "skipped": False}


@router.post("/read-all")
def read_all(request: Request):
    user = current_user(request)
    return {"ok": True, "marked_read": svc.mark_all_read(user["id"]),
            "unread_count": 0}


@router.post("/{notification_id}/read")
def mark_read(notification_id: int, request: Request):
    user = current_user(request)
    item = svc.mark_read(user["id"], notification_id)
    if item is None:
        raise HTTPException(status_code=404,
                            detail="Notificação não encontrada.")
    return {"notification": item,
            "unread_count": svc.unread_count(user["id"])}


@router.post("/{notification_id}/archive")
def archive(notification_id: int, request: Request):
    user = current_user(request)
    item = svc.archive(user["id"], notification_id)
    if item is None:
        raise HTTPException(status_code=404,
                            detail="Notificação não encontrada.")
    return {"notification": item,
            "unread_count": svc.unread_count(user["id"])}


@router.delete("/{notification_id}")
def delete(notification_id: int, request: Request):
    user = current_user(request)
    if not svc.delete(user["id"], notification_id):
        raise HTTPException(status_code=404,
                            detail="Notificação não encontrada.")
    return {"ok": True}
