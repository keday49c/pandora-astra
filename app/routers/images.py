"""Imagens SDXL locais (Pandora Astra v0.6) — job assíncrono + PNG real.

POST /api/v1/images/generate        → 202 + job (fila GPU, 1 por vez)
GET  /api/v1/images/status          → disponibilidade honesta + cota
GET  /api/v1/images/jobs            → minhas imagens/jobs (50 recentes)
GET  /api/v1/images/jobs/{id}       → status/progresso real (polling)
GET  /api/v1/images/jobs/{id}/stream→ SSE até concluir/falhar
GET  /api/v1/images/jobs/{id}/file.png     → PNG inline (preview <img>)
GET  /api/v1/images/jobs/{id}/download.png → PNG attachment

Isolamento: job de outro usuário = 404 em tudo (mesmo padrão do Builder).
Modelo/GPU indisponível = 503 honesto sem reservar cota nem criar job.
Nunca imagem falsa: PNG só existe se o SDXL local gerou de verdade.

INTEGRAÇÃO (coordenador): registrar este router em app/main.py E remover
o stub POST /images/generate de app/routers/builder.py (senão o stub
registrado primeiro continua respondendo 503). Ver relatório da frente.
"""
from __future__ import annotations

import asyncio
import json

from fastapi import APIRouter, HTTPException, Request
from fastapi.responses import FileResponse, StreamingResponse
from pydantic import BaseModel, Field

from .. import db
from ..deps import current_user, get_settings, workspace_of
from ..services import image_gen
from ..services import jobs as jobs_service
from ..services.quotas import (QuotaExceeded, record_usage,
                               reserve_daily_kind, used_today_kind, effective_plan_id)

router = APIRouter(prefix="/api/v1/images", tags=["images"])


class ImageGenerateIn(BaseModel):
    prompt: str = Field(min_length=1, max_length=2000)
    negative_prompt: str | None = Field(default=None, max_length=1000)
    size: str | None = Field(default=None, max_length=20)  # ex.: 1024x1024
    width: int | None = Field(default=None, ge=512, le=1536)
    height: int | None = Field(default=None, ge=512, le=1536)
    seed: int | None = Field(default=None, ge=0, le=2**31 - 1)
    steps: int | None = Field(default=None, ge=10, le=50)
    guidance_scale: float | None = Field(default=None, ge=1.0, le=15.0)


def _quota_429(fn) -> None:
    try:
        fn()
    except QuotaExceeded as exc:
        raise HTTPException(status_code=429, detail=exc.message) from exc


def _queue_position(job_id: int) -> int | None:
    row = db.query_one(
        "SELECT COUNT(*) AS n FROM jobs WHERE kind = ?"
        " AND status IN ('queued', 'running') AND id <= ?",
        (image_gen.KIND, job_id))
    return int(row["n"]) if row else None


def _job_response(row) -> dict:
    data = jobs_service.job_dict(row)
    data.pop("payload", None)  # payload é interno (retomada de fila)
    data["poll_url"] = f"/api/v1/images/jobs/{data['id']}"
    data["stream_url"] = f"/api/v1/images/jobs/{data['id']}/stream"
    if data["status"] in ("queued", "running"):
        data["queue_position"] = _queue_position(data["id"])
    return data


def _own_image_job(request: Request, job_id: int):
    user = current_user(request)
    row = db.query_one(
        "SELECT * FROM jobs WHERE id = ? AND user_id = ? AND kind = ?",
        (job_id, user["id"], image_gen.KIND))
    if row is None:
        raise HTTPException(status_code=404, detail="Imagem não encontrada.")
    return user, row


@router.get("/status")
def image_status(request: Request):
    user = current_user(request)
    settings = get_settings(request)
    state = image_gen.availability(settings)
    limit = image_gen.image_daily_limit(settings, user)
    used = used_today_kind(user["id"], image_gen.KIND)
    queued = db.query_one(
        "SELECT COUNT(*) AS n FROM jobs WHERE kind = ?"
        " AND status IN ('queued', 'running')", (image_gen.KIND,))
    return {
        "available": state["available"],
        "reason": state["reason"],
        "model": image_gen.MODEL_NAME if state["available"] else None,
        "sizes": sorted(image_gen.SIZE_PRESETS),
        "queue": {"waiting_or_running": int(queued["n"]) if queued else 0,
                  "concurrency": 1},
        "quota": {"daily_limit": limit, "used_today": used,
                  "remaining_today": max(0, limit - used),
                  "plan_id": effective_plan_id(user)},
    }


@router.post("/generate", status_code=202)
def generate_image(payload: ImageGenerateIn, request: Request):
    """Enfileira a geração SDXL local e responde na hora (202).

    Acompanhe em GET /api/v1/images/jobs/{job_id} ou .../stream (SSE).
    503 honesto se modelo/GPU indisponível (sem cota, sem job);
    429 se a cota diária de imagens do plano acabou.
    """
    user = current_user(request)
    settings = get_settings(request)
    prompt = payload.prompt.strip()
    if not prompt:
        raise HTTPException(status_code=422, detail="Descreva a imagem.")
    try:
        width, height = image_gen.resolve_size(
            payload.size, payload.width, payload.height)
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    state = image_gen.availability(settings)
    if not state["available"]:
        raise HTTPException(status_code=503, detail=state["reason"])
    _quota_429(lambda: image_gen.check_image_storage(
        settings, user, image_gen._ESTIMATED_PNG_BYTES))
    _quota_429(lambda: reserve_daily_kind(
        settings, user, workspace_of(user), image_gen.KIND, "imagens",
        {"reserved": True, "width": width, "height": height},
        limit=image_gen.image_daily_limit(settings, user)))

    seed = payload.seed if payload.seed is not None else image_gen.new_seed()
    job_payload = {
        "user_id": user["id"], "workspace_id": workspace_of(user),
        "prompt": prompt,
        "negative_prompt": (payload.negative_prompt or "").strip() or None,
        "width": width, "height": height, "seed": seed,
        "steps": payload.steps, "guidance_scale": payload.guidance_scale,
    }
    job_id = jobs_service.create_job(
        user["id"], workspace_of(user), image_gen.KIND,
        status="queued", detail=f"imagem: {prompt[:80]}",
        payload=job_payload)
    # Cota já reservada atomicamente acima; falha reembolsa
    # (image_generation_refund).
    image_gen.spawn_image_job(settings, job_id, job_payload)
    row = db.query_one("SELECT * FROM jobs WHERE id = ?", (job_id,))
    return _job_response(row)


@router.get("/jobs")
def list_image_jobs(request: Request):
    user = current_user(request)
    rows = db.query_all(
        "SELECT * FROM jobs WHERE user_id = ? AND kind = ?"
        " ORDER BY id DESC LIMIT 50", (user["id"], image_gen.KIND))
    return {"jobs": [_job_response(r) for r in rows]}


@router.get("/jobs/{job_id}")
def get_image_job(job_id: int, request: Request):
    _, row = _own_image_job(request, job_id)
    return _job_response(row)


@router.get("/jobs/{job_id}/stream")
async def stream_image_job(job_id: int, request: Request):
    """SSE: emite o job a cada mudança de etapa/progresso até o fim."""
    _own_image_job(request, job_id)

    async def events():
        last = None
        for _ in range(1800):  # teto de 30 min por conexão
            if await request.is_disconnected():
                return
            row = db.query_one("SELECT * FROM jobs WHERE id = ?", (job_id,))
            data = _job_response(row)
            snapshot = (data["status"], data["progress"], data["stage"])
            if snapshot != last:
                last = snapshot
                yield ("event: job\ndata: "
                       + json.dumps(data, ensure_ascii=False) + "\n\n")
            if data["status"] in jobs_service.TERMINAL:
                return
            await asyncio.sleep(1)
        yield "event: timeout\ndata: {}\n\n"

    return StreamingResponse(
        events(), media_type="text/event-stream",
        headers={"Cache-Control": "no-store", "X-Accel-Buffering": "no"})


def _png_response(request: Request, job_id: int, *, attachment: bool):
    user, row = _own_image_job(request, job_id)
    settings = get_settings(request)
    if row["status"] != "completed":
        raise HTTPException(
            status_code=409,
            detail=f"Imagem ainda não está pronta (status: {row['status']}).")
    path = image_gen.image_path(settings, user["id"], job_id)
    if not path.is_file():
        raise HTTPException(status_code=410,
                            detail="Arquivo da imagem não está mais no storage.")
    return FileResponse(
        path, media_type="image/png",
        filename=f"pandora-astra-{job_id}.png" if attachment else None,
        headers={"Cache-Control": "private, no-store",
                 "X-Content-Type-Options": "nosniff"})


@router.get("/jobs/{job_id}/file.png")
def image_file(job_id: int, request: Request):
    return _png_response(request, job_id, attachment=False)


@router.get("/jobs/{job_id}/download.png")
def image_download(job_id: int, request: Request):
    return _png_response(request, job_id, attachment=True)
