"""Rotas de mídia (v0.7): voz, transcrição e vídeo slideshow.

Integração (app/main.py, outra frente): importar ``media`` de
``.routers`` e ``app.include_router(media.router)`` junto dos demais;
no lifespan, chamar ``media.resume_pending_video_jobs(settings)``
(como já faz com ``builder.resume_pending_jobs``) para retomar fila e
reembolsar jobs órfãos de restart.

Cotas por plano (backend, ledger): ``media_tts``, ``media_transcribe``
e ``media_video`` — mesmo teto diário do plano por tipo, reservadas
antes de executar e reembolsadas em falha/indisponibilidade.
"""
from __future__ import annotations

import asyncio
import json
import re
import shutil
import threading
import uuid
from pathlib import Path

from fastapi import (APIRouter, File, Form, HTTPException, Request,
                     UploadFile)
from fastapi.responses import FileResponse, Response
from pydantic import BaseModel, Field

from .. import db
from ..deps import current_user, get_settings, workspace_of
from ..security import now_iso
from ..services import governor
from ..services import jobs as jobs_service
from ..services import media as media_service
from ..services.quotas import QuotaExceeded, record_usage, reserve_daily_kind

router = APIRouter(prefix="/api/v1/media", tags=["media"])



def _reserve(settings, user, workspace_id: int, kind: str, label: str,
             metadata: dict | None = None) -> None:
    try:
        reserve_daily_kind(settings, user, workspace_id, kind, label,
                           metadata or {})
    except QuotaExceeded as exc:
        raise HTTPException(status_code=429, detail=exc.message) from exc


def _refund(user_id: int, workspace_id: int, kind: str, reason: str) -> None:
    record_usage(user_id, workspace_id, f"{kind}_refund", -1,
                 {"reason": reason[:200]})


def _spawn_video(settings, job_id: int, payload: dict) -> None:
    def _target():
        # Governor media com teto próprio 3 (ffmpeg pesado de CPU); o
        # slot interno do execute_video_job contabiliza a montagem.
        with governor.slot("media", settings.data_dir, timeout=600,
                           caller="media_video_job", ceiling=3):
            media_service.execute_video_job(settings, job_id, payload)
    threading.Thread(target=_target, daemon=True,
                     name=f"media-video-{job_id}").start()


def resume_pending_video_jobs(settings) -> dict:
    """Retoma vídeos enfileirados; órfãos 'running' falham com reembolso."""
    resumed = refunded = 0
    for row in db.query_all(
            "SELECT * FROM jobs WHERE kind = 'media_video'"
            " AND status IN ('queued', 'running') ORDER BY id"):
        payload = json.loads(row["payload"]) if row["payload"] else None
        if row["status"] == "queued" and payload:
            _spawn_video(settings, row["id"], payload)
            resumed += 1
        elif jobs_service.finish_job(
                row["id"], "failed",
                "Interrompido por reinício do servidor; cota reembolsada.",
                error="restart"):
            record_usage(row["user_id"], row["workspace_id"],
                         "media_video_refund", -1,
                         {"job_id": row["id"], "reason": "restart"})
            if payload:
                shutil.rmtree(payload.get("input_dir", ""),
                              ignore_errors=True)
            refunded += 1
    return {"resumed": resumed, "refunded": refunded}


@router.get("/capabilities")
def media_capabilities(request: Request):
    current_user(request)
    return media_service.capabilities()


# ---------------------------------------------------------------------------
# Voz (TTS)
# ---------------------------------------------------------------------------

class TtsIn(BaseModel):
    text: str = Field(min_length=1, max_length=media_service.TTS_MAX_CHARS)
    voice: str = Field(default="", max_length=120)
    rate: int = Field(default=0, ge=-10, le=10)
    lang: str = Field(default="pt-BR", max_length=20)


@router.post("/tts")
def text_to_speech(payload: TtsIn, request: Request):
    """Texto → WAV real (arquivo no corpo; metadados nos headers X-TTS-*)."""
    user = current_user(request)
    settings = get_settings(request)
    workspace_id = workspace_of(user)
    _reserve(settings, user, workspace_id, "media_tts", "voz (TTS)",
             {"chars": len(payload.text)})
    try:
        with governor.slot("media", settings.data_dir, timeout=30,
                           caller="media_tts", ceiling=4):
            result = media_service.synthesize_tts(
                payload.text, voice=payload.voice, rate=payload.rate,
                lang=payload.lang)
        artifact_id, _ = media_service.save_media_artifact(
            settings, user, workspace_id, "audio",
            f"Voz — {payload.text.strip()[:60]}.wav", result["wav"], "wav")
    except media_service.MediaUnavailable as exc:
        _refund(user["id"], workspace_id, "media_tts", str(exc))
        raise HTTPException(status_code=503, detail=str(exc)) from exc
    except QuotaExceeded as exc:
        _refund(user["id"], workspace_id, "media_tts", exc.message)
        raise HTTPException(status_code=429, detail=exc.message) from exc
    except media_service.MediaError as exc:
        _refund(user["id"], workspace_id, "media_tts", str(exc))
        raise HTTPException(status_code=502, detail=str(exc)) from exc
    headers = {
        "X-Artifact-Id": str(artifact_id),
        "X-TTS-Provider": result["provider"],
        "X-TTS-Local": "true" if result["local"] else "false",
        "X-TTS-Voice": result["voice"],
        "Content-Disposition": 'attachment; filename="voz.wav"',
    }
    if result["duration_seconds"] is not None:
        headers["X-Audio-Duration-Seconds"] = str(result["duration_seconds"])
    return Response(content=result["wav"], media_type="audio/wav",
                    headers=headers)


# ---------------------------------------------------------------------------
# Transcrição
# ---------------------------------------------------------------------------

@router.post("/transcribe")
async def transcribe(request: Request, file: UploadFile = File(...),
                     lang: str = Form("pt")):
    user = current_user(request)
    settings = get_settings(request)
    workspace_id = workspace_of(user)
    data = await file.read()
    if len(data) > settings.max_upload_bytes:
        raise HTTPException(
            status_code=413,
            detail=f"Áudio acima do limite de "
                   f"{settings.max_upload_bytes // (1024 * 1024)} MB.")
    _reserve(settings, user, workspace_id, "media_transcribe",
             "transcrições", {"filename": file.filename,
                               "size_bytes": len(data)})
    try:
        # Whisper é CPU-bound e pode demorar: fora do event loop e na
        # fila adaptativa media do governor (teto próprio 2).
        def _transcribe():
            with governor.slot("media", settings.data_dir, timeout=300,
                               caller="media_transcribe", ceiling=2):
                return media_service.transcribe_audio(
                    data, file.filename or "audio.wav", lang=lang)
        result = await asyncio.to_thread(_transcribe)
    except media_service.MediaUnavailable as exc:
        _refund(user["id"], workspace_id, "media_transcribe", str(exc))
        raise HTTPException(status_code=503, detail=str(exc)) from exc
    except media_service.MediaError as exc:
        _refund(user["id"], workspace_id, "media_transcribe", str(exc))
        raise HTTPException(status_code=502, detail=str(exc)) from exc
    now = now_iso()
    artifact_id = db.execute(
        "INSERT INTO artifacts"
        " (workspace_id, owner_id, project_id, conversation_id, type, name,"
        "  content, storage_path, version, created_at, updated_at)"
        " VALUES (?, ?, NULL, NULL, 'document', ?, ?, NULL, 1, ?, ?)",
        (workspace_id, user["id"],
         f"Transcrição — {file.filename or 'áudio'}",
         result["text"], now, now))
    return {**result, "artifact_id": artifact_id,
            "chars": len(result["text"])}


# ---------------------------------------------------------------------------
# Vídeo slideshow (job assíncrono)
# ---------------------------------------------------------------------------

class SlideIn(BaseModel):
    caption: str = Field(default="", max_length=500)
    seconds: float = Field(default=4.0, ge=1.0, le=60.0)
    image_base64: str | None = None
    background: str = Field(default="0x101828", max_length=20)


class VideoIn(BaseModel):
    title: str = Field(default="Vídeo Pandora Astra",
                       min_length=1, max_length=160)
    format: str = Field(default="16:9", max_length=10)
    slides: list[SlideIn] = Field(min_length=1,
                                  max_length=media_service.VIDEO_MAX_SLIDES)
    audio_artifact_id: int | None = None
    narration_text: str = Field(default="",
                                max_length=media_service.TTS_MAX_CHARS)


@router.post("/video", status_code=202)
def create_video(payload: VideoIn, request: Request):
    user = current_user(request)
    settings = get_settings(request)
    workspace_id = workspace_of(user)
    if payload.format not in media_service.VIDEO_FORMATS:
        raise HTTPException(
            status_code=422,
            detail=f"Formato inválido. Use: "
                   f"{', '.join(sorted(media_service.VIDEO_FORMATS))}.")
    if media_service.find_ffmpeg() is None:
        raise HTTPException(
            status_code=503,
            detail=media_service.capabilities()["video"]["reason"])
    total = sum(s.seconds for s in payload.slides)
    if total > media_service.VIDEO_MAX_TOTAL_SECONDS:
        raise HTTPException(
            status_code=422,
            detail=f"Duração total acima de "
                   f"{media_service.VIDEO_MAX_TOTAL_SECONDS}s.")
    if payload.audio_artifact_id and payload.narration_text.strip():
        raise HTTPException(
            status_code=422,
            detail="Escolha áudio de artefato OU narração, não os dois.")

    input_dir = (settings.storage_dir / "media_jobs"
                 / uuid.uuid4().hex)
    input_dir.mkdir(parents=True, exist_ok=True)
    try:
        slides = []
        for index, slide in enumerate(payload.slides):
            entry = {"caption": slide.caption, "seconds": slide.seconds,
                     "background": slide.background
                     if re.fullmatch(r"0x[0-9a-fA-F]{6}", slide.background)
                     else "0x101828",
                     "image_file": None}
            if slide.image_base64:
                try:
                    data, ext = media_service.decode_slide_image(
                        slide.image_base64)
                except media_service.MediaError as exc:
                    raise HTTPException(status_code=422,
                                        detail=str(exc)) from exc
                name = f"slide-{index:03d}.{ext}"
                (input_dir / name).write_bytes(data)
                entry["image_file"] = name
            slides.append(entry)
        spec = {"title": payload.title, "format": payload.format,
                "slides": slides,
                "narration_text": payload.narration_text.strip(),
                "audio_file": None}
        if payload.audio_artifact_id:
            artifact = db.query_one(
                "SELECT * FROM artifacts WHERE id = ? AND owner_id = ?"
                " AND type = 'audio'",
                (payload.audio_artifact_id, user["id"]))
            source = media_service.resolve_storage_path(
                settings, artifact["storage_path"]) if artifact else None
            if source is None:
                raise HTTPException(
                    status_code=404,
                    detail="Artefato de áudio não encontrado.")
            name = f"audio{source.suffix.lower() or '.wav'}"
            shutil.copyfile(source, input_dir / name)
            spec["audio_file"] = name
        (input_dir / "spec.json").write_text(
            json.dumps(spec, ensure_ascii=False), encoding="utf-8")
    except HTTPException:
        shutil.rmtree(input_dir, ignore_errors=True)
        raise

    _reserve(settings, user, workspace_id, "media_video", "vídeos",
             {"slides": len(slides), "format": payload.format})
    job_payload = {"user_id": user["id"], "workspace_id": workspace_id,
                   "input_dir": str(input_dir)}
    job_id = jobs_service.create_job(
        user["id"], workspace_id, "media_video", status="queued",
        detail=f"Vídeo: {payload.title}", payload=job_payload)
    _spawn_video(settings, job_id, job_payload)
    row = db.query_one("SELECT * FROM jobs WHERE id = ?", (job_id,))
    return _job_response(row)


def _job_response(row) -> dict:
    data = jobs_service.job_dict(row)
    data.pop("payload", None)  # interno (retomada de fila)
    data["poll_url"] = f"/api/v1/media/jobs/{data['id']}"
    return data


@router.get("/jobs/{job_id}")
def get_media_job(job_id: int, request: Request):
    user = current_user(request)
    row = db.query_one(
        "SELECT * FROM jobs WHERE id = ? AND user_id = ?"
        " AND kind IN ('media_video', 'media_tts', 'media_transcribe')",
        (job_id, user["id"]))
    if row is None:
        raise HTTPException(status_code=404, detail="Job não encontrado.")
    return _job_response(row)


# ---------------------------------------------------------------------------
# Download/listagem de artefatos de mídia
# ---------------------------------------------------------------------------

_MEDIA_TYPES = {"audio": "audio/wav", "video": "video/mp4"}


@router.get("/artifacts")
def list_media_artifacts(request: Request, type: str | None = None):
    user = current_user(request)
    sql = ("SELECT id, type, name, storage_path, created_at, updated_at"
           " FROM artifacts WHERE owner_id = ? AND type IN ('audio', 'video')"
           " AND storage_path IS NOT NULL")
    params: list = [user["id"]]
    if type in _MEDIA_TYPES:
        sql += " AND type = ?"
        params.append(type)
    rows = db.query_all(sql + " ORDER BY id DESC LIMIT 100", tuple(params))
    items = []
    for row in rows:
        item = dict(row)
        item.pop("storage_path", None)
        item["download_url"] = f"/api/v1/media/download/{row['id']}"
        items.append(item)
    return {"artifacts": items}


@router.get("/download/{artifact_id}")
def download_media(artifact_id: int, request: Request):
    user = current_user(request)
    settings = get_settings(request)
    artifact = db.query_one(
        "SELECT * FROM artifacts WHERE id = ? AND owner_id = ?"
        " AND type IN ('audio', 'video')",
        (artifact_id, user["id"]))
    path = media_service.resolve_storage_path(
        settings, artifact["storage_path"]) if artifact else None
    if path is None:
        raise HTTPException(status_code=404,
                            detail="Arquivo de mídia não encontrado.")
    return FileResponse(
        path, media_type=_MEDIA_TYPES.get(artifact["type"],
                                          "application/octet-stream"),
        filename=Path(artifact["name"]).name or path.name)
