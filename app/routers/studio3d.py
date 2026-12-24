"""Rotas do Estúdio 3D (seção 19) + colaboração base (seção 66).

Integração (app/main.py, outra frente): importar ``studio3d`` de
``.routers`` e ``app.include_router(studio3d.router)`` — o router de
colaboração (/api/v1/collaboration) já vem incluído neste router.
A página do editor é asset estático já servido pelo mount existente:
``/assets/estudio-3d.html`` (só falta linkar na SPA).

Cotas: cenas por plano + armazenamento (serviço); exportação com cota
diária por plano (kind ``studio3d_export`` no ledger, reembolsada em
falha); convites com cota diária (kind ``collab_invite``) + teto de
colaboradores por plano. Permissões viewer/editor/owner aplicadas em
todas as rotas daqui e das de música; leitura compartilhada nas rotas
existentes = usar ``services.studio3d.access_role`` (ver docstring do
serviço).
"""
from __future__ import annotations

import html
import json
import re

from fastapi import APIRouter, HTTPException, Request
from fastapi.responses import Response
from pydantic import BaseModel, Field

from ..deps import current_user, get_settings, workspace_of
from ..services import governor
from ..services import studio3d as studio
from ..services.quotas import QuotaExceeded, record_usage, reserve_daily_kind

# Router raiz sem prefixo: um único include_router(studio3d.router) no
# main registra /api/v1/studio3d/* e /api/v1/collaboration/*.
router = APIRouter()
studio_router = APIRouter(prefix="/api/v1/studio3d", tags=["studio3d"])
collaboration_router = APIRouter(prefix="/api/v1/collaboration",
                                 tags=["collaboration"])
EXPORT_KIND = "studio3d_export"
INVITE_KIND = "collab_invite"


class SceneIn(BaseModel):
    scene: dict
    project_id: int | None = None


class ExportIn(BaseModel):
    scene: dict
    format: str = Field(default="gltf", max_length=10)


class InviteIn(BaseModel):
    email: str = Field(max_length=200)
    role: str = Field(default="viewer", max_length=20)
    workspace_id: int | None = None
    project_id: int | None = None


class RespondIn(BaseModel):
    token: str | None = Field(default=None, max_length=200)


def _collab_http(exc: studio.CollabError) -> HTTPException:
    return HTTPException(status_code=exc.status, detail=exc.message)


def _reserve_export(settings, user, workspace_id: int, fmt: str) -> None:
    try:
        reserve_daily_kind(settings, user, workspace_id, EXPORT_KIND,
                           "exportações 3D", {"format": fmt})
    except QuotaExceeded as exc:
        raise HTTPException(status_code=429, detail=exc.message) from exc


def _export_response(settings, scene: dict, fmt: str) -> Response:
    with governor.slot("render", settings.data_dir, timeout=15,
                       caller="studio3d_export", ceiling=4):
        return _export_response_locked(scene, fmt)


def _export_response_locked(scene: dict, fmt: str) -> Response:
    name = re.sub(r"[^A-Za-z0-9_-]+", "-",
                  str(scene.get("name") or "cena-3d")).strip("-") or "cena-3d"
    if fmt == "obj":
        return Response(
            content=studio.export_obj(scene), media_type="text/plain",
            headers={"Content-Disposition":
                     f'attachment; filename="{name}.obj"'})
    if fmt == "gltf":
        return Response(
            content=json.dumps(studio.export_gltf(scene),
                               ensure_ascii=False),
            media_type="model/gltf+json",
            headers={"Content-Disposition":
                     f'attachment; filename="{name}.gltf"'})
    raise HTTPException(status_code=422,
                        detail="Formato inválido: use gltf ou obj.")


# ---------------------------------------------------------------------------
# Estúdio 3D
# ---------------------------------------------------------------------------

@studio_router.get("/capabilities")
def studio_capabilities(request: Request):
    current_user(request)
    return studio.capabilities()


@studio_router.get("/default-scene")
def default_scene(request: Request):
    current_user(request)
    return {"scene": studio.default_scene()}


@studio_router.post("/scenes", status_code=201)
def create_scene(payload: SceneIn, request: Request):
    user = current_user(request)
    try:
        scene = studio.create_scene(user, workspace_of(user), payload.scene,
                                    project_id=int(payload.project_id or 0))
    except studio.CollabError as exc:
        raise _collab_http(exc) from exc
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    record_usage(user["id"], scene["workspace_id"], "studio3d_scene_save",
                 1, {"scene_id": scene["id"]})
    return {"scene": scene}


@studio_router.get("/scenes")
def list_scenes(request: Request):
    return studio.list_scenes(current_user(request))


@studio_router.get("/scenes/{scene_id}")
def get_scene(scene_id: int, request: Request):
    user = current_user(request)
    row = studio.get_scene_row(scene_id)
    if row is None:
        raise HTTPException(status_code=404, detail="Cena não encontrada.")
    role = studio.access_role(user["id"], row["workspace_id"],
                              row["project_id"])
    if not studio.can_read(role):
        raise HTTPException(status_code=404, detail="Cena não encontrada.")
    return {"scene": studio.scene_dict(row, access=role)}


@studio_router.put("/scenes/{scene_id}")
def update_scene(scene_id: int, payload: SceneIn, request: Request):
    user = current_user(request)
    try:
        scene = studio.update_scene(user, scene_id, payload.scene)
    except studio.CollabError as exc:
        raise _collab_http(exc) from exc
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    record_usage(user["id"], scene["workspace_id"], "studio3d_scene_save",
                 1, {"scene_id": scene_id})
    return {"scene": scene}


@studio_router.delete("/scenes/{scene_id}")
def delete_scene(scene_id: int, request: Request):
    try:
        studio.delete_scene(current_user(request), scene_id)
    except studio.CollabError as exc:
        raise _collab_http(exc) from exc
    return {"ok": True}


@studio_router.get("/scenes/{scene_id}/export")
def export_saved_scene(scene_id: int, request: Request,
                       format: str = "gltf"):
    user = current_user(request)
    row = studio.get_scene_row(scene_id)
    if row is None or not studio.can_read(studio.access_role(
            user["id"], row["workspace_id"], row["project_id"])):
        raise HTTPException(status_code=404, detail="Cena não encontrada.")
    fmt = format.lower()
    if fmt not in ("gltf", "obj"):
        raise HTTPException(status_code=422,
                            detail="Formato inválido: use gltf ou obj.")
    _reserve_export(get_settings(request), user, row["workspace_id"], fmt)
    try:
        return _export_response(get_settings(request),
                                json.loads(row["scene_json"]), fmt)
    except Exception:
        record_usage(user["id"], row["workspace_id"],
                     f"{EXPORT_KIND}_refund", -1,
                     {"reason": "falha na exportação"})
        raise


@studio_router.post("/export")
def export_unsaved_scene(payload: ExportIn, request: Request):
    """Exporta a cena enviada sem salvar (editor standalone)."""
    user = current_user(request)
    fmt = payload.format.lower()
    if fmt not in ("gltf", "obj"):
        raise HTTPException(status_code=422,
                            detail="Formato inválido: use gltf ou obj.")
    try:
        scene = studio.normalize_scene(payload.scene)
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    _reserve_export(get_settings(request), user, workspace_of(user), fmt)
    try:
        return _export_response(get_settings(request), scene, fmt)
    except Exception:
        record_usage(user["id"], workspace_of(user),
                     f"{EXPORT_KIND}_refund", -1,
                     {"reason": "falha na exportação"})
        raise


# ---------------------------------------------------------------------------
# Colaboração base
# ---------------------------------------------------------------------------

def _send_invite_email(settings, inviter, invite: dict, token: str) -> str:
    """Tenta enviar pelo e-mail transacional existente; nunca simula.

    Devolve 'sent', 'not_configured' ou 'failed'. Sem envio, o dono
    recebe o link na resposta para compartilhar manualmente; quem foi
    convidado também pode aceitar logado com o mesmo e-mail
    (GET /collaboration/invites/mine), sem depender do link.
    """
    from ..services.email import EmailError, EmailNotConfigured, send_email

    target = ("projeto" if invite["project_id"] else "workspace")
    link = (f"{settings.public_base_url}/convite-colaboracao"
            f"?token={token}")
    role_label = "editor" if invite["role"] == "editor" else "visualizador"
    plain = (
        f"Olá!\n\n{inviter['name']} convidou você para colaborar como "
        f"{role_label} em um {target} no Pandora Astra.\n\n"
        f"Abra o link para aceitar (vale por {studio.INVITE_TTL_DAYS} "
        f"dias; entre ou crie conta com este mesmo e-mail):\n{link}\n\n"
        "Se você não esperava este convite, ignore este e-mail.\n\n"
        "Pandora Astra — https://astra.lamayoai.com\n")
    body_html = (
        "<div style=\"font-family:Arial,sans-serif;max-width:520px;"
        "margin:auto\"><h2>Pandora Astra</h2>"
        f"<p>{html.escape(inviter['name'])} convidou você para colaborar "
        f"como <b>{role_label}</b> em um {target}.</p>"
        f"<p><a href=\"{link}\" style=\"display:inline-block;"
        "padding:12px 20px;background:#8366FF;color:#fff;"
        "border-radius:10px;text-decoration:none\">Aceitar convite</a></p>"
        f"<p>O link vale por {studio.INVITE_TTL_DAYS} dias. Entre ou "
        "crie conta com este mesmo e-mail.</p></div>")
    try:
        send_email(settings, invite["email"],
                   "Pandora Astra — convite para colaborar", plain, body_html)
        return "sent"
    except EmailNotConfigured:
        return "not_configured"
    except EmailError:
        return "failed"


@collaboration_router.post("/invites", status_code=201)
def create_invite(payload: InviteIn, request: Request):
    user = current_user(request)
    settings = get_settings(request)
    try:
        reserve_daily_kind(settings, user, workspace_of(user), INVITE_KIND,
                           "convites de colaboração",
                           {"role": payload.role,
                            "project_id": payload.project_id})
    except QuotaExceeded as exc:
        raise HTTPException(status_code=429, detail=exc.message) from exc
    try:
        invite, token = studio.create_invite(
            user, payload.email, role=payload.role,
            workspace_id=payload.workspace_id,
            project_id=payload.project_id)
    except studio.CollabError as exc:
        record_usage(user["id"], workspace_of(user),
                     f"{INVITE_KIND}_refund", -1,
                     {"reason": "invite_failed"})
        raise _collab_http(exc) from exc
    email_status = _send_invite_email(settings, user, invite, token)
    studio.set_invite_email_status(invite["id"], email_status)
    invite["email_status"] = email_status
    invite["invite_link"] = (
        f"{settings.public_base_url}/convite-colaboracao?token={token}")
    return {"invite": invite}


@collaboration_router.get("/invites")
def list_invites(request: Request, workspace_id: int | None = None,
                 project_id: int | None = None):
    try:
        invites = studio.list_invites(current_user(request),
                                      workspace_id, project_id)
    except studio.CollabError as exc:
        raise _collab_http(exc) from exc
    return {"invites": invites}


@collaboration_router.get("/invites/mine")
def my_invites(request: Request):
    return {"invites": studio.my_pending_invites(current_user(request))}


@collaboration_router.post("/invites/{invite_id}/accept")
def accept_invite(invite_id: int, request: Request,
                  payload: RespondIn | None = None):
    try:
        result = studio.respond_invite(
            current_user(request), accept=True, invite_id=invite_id,
            token=payload.token if payload else None)
    except studio.CollabError as exc:
        raise _collab_http(exc) from exc
    return result


@collaboration_router.post("/invites/{invite_id}/decline")
def decline_invite(invite_id: int, request: Request,
                   payload: RespondIn | None = None):
    try:
        result = studio.respond_invite(
            current_user(request), accept=False, invite_id=invite_id,
            token=payload.token if payload else None)
    except studio.CollabError as exc:
        raise _collab_http(exc) from exc
    return result


@collaboration_router.post("/invites/accept-by-token")
def accept_by_token(payload: RespondIn, request: Request):
    if not payload.token:
        raise HTTPException(status_code=422, detail="Token é obrigatório.")
    try:
        return studio.respond_invite(current_user(request), accept=True,
                                     token=payload.token)
    except studio.CollabError as exc:
        raise _collab_http(exc) from exc


@collaboration_router.delete("/invites/{invite_id}")
def revoke_invite(invite_id: int, request: Request):
    try:
        return studio.revoke_invite(current_user(request), invite_id)
    except studio.CollabError as exc:
        raise _collab_http(exc) from exc


@collaboration_router.get("/members")
def list_members(request: Request, workspace_id: int | None = None,
                 project_id: int | None = None):
    try:
        return studio.list_members(current_user(request),
                                   workspace_id, project_id)
    except studio.CollabError as exc:
        raise _collab_http(exc) from exc


@collaboration_router.delete("/members/{member_id}")
def revoke_member(member_id: int, request: Request):
    try:
        return studio.revoke_member(current_user(request), member_id)
    except studio.CollabError as exc:
        raise _collab_http(exc) from exc


@collaboration_router.get("/shared")
def shared_with_me(request: Request):
    return studio.shared_with_me(current_user(request))


router.include_router(studio_router)
router.include_router(collaboration_router)
