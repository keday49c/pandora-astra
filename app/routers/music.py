"""Rotas de música procedural (seção 18).

Integração (app/main.py, outra frente): importar ``music`` de
``.routers`` e ``app.include_router(music.router)`` junto dos demais.
Nenhuma outra alteração é necessária (tabela criada pelo serviço).

Rótulo obrigatório na interface: composição procedural gerada por
código — NÃO é IA generativa. Cota diária por plano (kind
``music_generate`` no ledger, reservada antes e reembolsada em falha)
+ armazenamento do plano. Leitura/download compartilhados via
colaboração (viewer/editor do workspace/projeto); renomear exige
editor; excluir é só do dono.
"""
from __future__ import annotations

from fastapi import APIRouter, HTTPException, Request
from fastapi.responses import FileResponse
from pydantic import BaseModel, Field

from .. import db
from ..deps import current_user, get_settings, workspace_of
from ..security import now_iso
from ..services import governor
from ..services import music as music_service
from ..services import studio3d as collab
from ..services.quotas import QuotaExceeded, record_usage, reserve_daily_kind

router = APIRouter(prefix="/api/v1/music", tags=["music"])
KIND = "music_generate"


class GenerateIn(BaseModel):
    title: str = Field(default="", max_length=120)
    style: str = Field(default="pop", max_length=30)
    bpm: int | None = Field(default=None, ge=music_service.MIN_BPM,
                            le=music_service.MAX_BPM)
    scale: str = Field(default="maior", max_length=30)
    root: str = Field(default="C", max_length=3)
    bars: int = Field(default=8, ge=music_service.MIN_BARS,
                      le=music_service.MAX_BARS)
    seed: int | None = None
    project_id: int | None = None
    volumes: dict | None = None


class RenameIn(BaseModel):
    title: str = Field(min_length=1, max_length=120)


def _track_with_access(request: Request, track_id: int):
    user = current_user(request)
    row = music_service.get_track_row(track_id)
    if row is None:
        raise HTTPException(status_code=404, detail="Faixa não encontrada.")
    role = collab.access_role(user["id"], row["workspace_id"],
                              row["project_id"])
    if not collab.can_read(role):
        raise HTTPException(status_code=404, detail="Faixa não encontrada.")
    return user, row, role


@router.get("/capabilities")
def music_capabilities(request: Request):
    current_user(request)
    return music_service.capabilities()


@router.post("/generate", status_code=201)
def generate(payload: GenerateIn, request: Request):
    """Gera WAV procedural real, salva a faixa e devolve metadados."""
    user = current_user(request)
    settings = get_settings(request)
    workspace_id = workspace_of(user)
    project_id = int(payload.project_id or 0)
    if project_id:
        project = db.query_one("SELECT * FROM projects WHERE id = ?",
                               (project_id,))
        if project is None or not collab.can_write(collab.access_role(
                user["id"], project["workspace_id"], project_id)):
            raise HTTPException(
                status_code=404,
                detail="Projeto não encontrado ou sem permissão de edição.")
        workspace_id = int(project["workspace_id"])
    try:
        reserve_daily_kind(settings, user, workspace_id, KIND,
                           "músicas procedurais",
                           {"style": payload.style, "scale": payload.scale,
                            "bpm": payload.bpm, "bars": payload.bars})
    except QuotaExceeded as exc:
        raise HTTPException(status_code=429, detail=exc.message) from exc
    try:
        with governor.slot("media", settings.data_dir, timeout=15,
                           caller="music_generate", ceiling=4):
            result = music_service.compose(
                style=payload.style, bpm=payload.bpm, scale=payload.scale,
                root=payload.root, bars=payload.bars, seed=payload.seed,
                volumes=payload.volumes)
        title = payload.title.strip() or (
            f"{result['style_label']} em {payload.root} "
            f"({result['scale_label']}, {result['bpm']} BPM)")
        row = music_service.save_track(settings, user, workspace_id, title,
                                       result, project_id=project_id)
    except ValueError as exc:
        record_usage(user["id"], workspace_id, f"{KIND}_refund", -1,
                     {"reason": str(exc)[:200]})
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    except QuotaExceeded as exc:
        record_usage(user["id"], workspace_id, f"{KIND}_refund", -1,
                     {"reason": exc.message[:200]})
        raise HTTPException(status_code=429, detail=exc.message) from exc
    except Exception:
        record_usage(user["id"], workspace_id, f"{KIND}_refund", -1,
                     {"reason": "erro interno na síntese"})
        raise
    return {"track": music_service.track_dict(row, access_role="owner"),
            "label": music_service.LABEL}


@router.get("/tracks")
def list_tracks(request: Request):
    user = current_user(request)
    music_service.ensure_schema()
    collab.ensure_schema()
    own = db.query_all(
        "SELECT * FROM music_tracks WHERE owner_id = ? ORDER BY id DESC",
        (user["id"],))
    shared = db.query_all(
        "SELECT t.* FROM music_tracks t"
        " JOIN collab_members m ON m.user_id = ?"
        "  AND m.workspace_id = t.workspace_id"
        "  AND (m.project_id = 0 OR m.project_id = t.project_id)"
        " WHERE t.owner_id != ? GROUP BY t.id ORDER BY t.id DESC",
        (user["id"], user["id"]))
    return {
        "tracks": [music_service.track_dict(r, "owner") for r in own],
        "shared_tracks": [
            music_service.track_dict(
                r, collab.access_role(user["id"], r["workspace_id"],
                                      r["project_id"])) for r in shared],
        "label": music_service.LABEL,
    }


@router.get("/tracks/{track_id}")
def get_track(track_id: int, request: Request):
    _, row, role = _track_with_access(request, track_id)
    return {"track": music_service.track_dict(row, role)}


@router.get("/tracks/{track_id}/download")
def download_track(track_id: int, request: Request):
    _, row, _ = _track_with_access(request, track_id)
    path = music_service.resolve_track_path(get_settings(request), row)
    if path is None:
        raise HTTPException(status_code=404,
                            detail="Arquivo da faixa não encontrado.")
    filename = "".join(c if c.isalnum() or c in " -_" else "-"
                       for c in row["title"]).strip() or "musica-procedural"
    return FileResponse(path, media_type="audio/wav",
                        filename=f"{filename}.wav")


@router.patch("/tracks/{track_id}")
def rename_track(track_id: int, payload: RenameIn, request: Request):
    _, row, role = _track_with_access(request, track_id)
    if not collab.can_write(role):
        raise HTTPException(
            status_code=403,
            detail="Seu papel é viewer: só leitura nesta faixa.")
    db.execute("UPDATE music_tracks SET title = ?, updated_at = ?"
               " WHERE id = ?",
               (payload.title.strip(), now_iso(), track_id))
    return {"track": music_service.track_dict(
        music_service.get_track_row(track_id), role)}


@router.delete("/tracks/{track_id}")
def delete_track(track_id: int, request: Request):
    user, row, role = _track_with_access(request, track_id)
    if row["owner_id"] != user["id"]:
        raise HTTPException(status_code=403,
                            detail="Só o dono pode excluir esta faixa.")
    path = music_service.resolve_track_path(get_settings(request), row)
    db.execute("DELETE FROM music_tracks WHERE id = ?", (track_id,))
    if path is not None:
        path.unlink(missing_ok=True)
    return {"ok": True}
