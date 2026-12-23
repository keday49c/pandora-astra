"""Executável real (.exe Windows / .apk Android) + download individual
de arquivos do projeto.

INTEGRAÇÃO (coordenador):
1. app/main.py: importar `executable` de .routers e
   `app.include_router(executable.router)`; no lifespan, chamar
   `executable_service.resume_pending_executable_jobs(settings)`
   (from .services import executable as executable_service), no mesmo
   padrão de builder.resume_pending_jobs.
2. app/routers/builder.py: remover o stub
   POST /builder/projects/{id}/build-executable (linhas ~505-508) —
   esta rota assume o mesmo caminho; e na capability
   "executable_build", status passa a vir de
   GET /api/v1/builder/executable-capabilities (windows/android
   available conforme toolchain da VM; macos sempre indisponível).
3. Frontend (tela do projeto): seletor Windows/Android/macOS a partir
   de executable-capabilities (desabilitar com `reason` visível),
   POST build-executable {platform} → polling do job → botão Baixar
   (result.download_url) com tamanho/hash; botão "Baixar" por arquivo
   usando GET /projects/{id}/files/{file_id}/download.
"""
from __future__ import annotations

import mimetypes
import re
from pathlib import Path

from fastapi import APIRouter, HTTPException, Request
from fastapi.responses import FileResponse, Response
from pydantic import BaseModel, Field

from .. import db
from ..deps import current_user, get_settings, workspace_of
from ..services import executable as executable_service
from ..services import jobs as jobs_service
from ..services.quotas import (
    QuotaExceeded,
    check_daily_kind_quota,
    check_storage_quota,
    record_usage,
    used_today_kind,
)
from .projects import _own_project

router = APIRouter(prefix="/api/v1", tags=["executable"])

# Dublê rotulado SÓ para testes (tests/test_executable.py). Produção: None.
BUILDER_OVERRIDE = None


class BuildIn(BaseModel):
    platform: str = Field(default="windows", max_length=20)


def _quota_429(fn) -> None:
    try:
        fn()
    except QuotaExceeded as exc:
        raise HTTPException(status_code=429, detail=exc.message) from exc


def _job_response(row) -> dict:
    data = jobs_service.job_dict(row)
    data.pop("payload", None)
    if isinstance(data.get("result"), dict):
        data["result"] = {k: v for k, v in data["result"].items()
                          if not k.startswith("_")}
    data["poll_url"] = f"/api/v1/builder/executable-jobs/{data['id']}"
    return data


def _own_build_job(request: Request, job_id: int):
    user = current_user(request)
    row = db.query_one(
        "SELECT * FROM jobs WHERE id = ? AND user_id = ? AND kind = ?",
        (job_id, user["id"], executable_service.JOB_KIND))
    if row is None:
        raise HTTPException(status_code=404, detail="Build não encontrado.")
    return user, row


@router.get("/builder/executable-capabilities")
def executable_capabilities(request: Request):
    """Disponibilidade real por plataforma p/ o seletor do frontend."""
    user = current_user(request)
    settings = get_settings(request)
    from ..services.quotas import daily_ai_limit
    return {
        "platforms": executable_service.toolchain_status(),
        "quota": {
            "kind": executable_service.USAGE_KIND,
            "used_today": used_today_kind(
                user["id"], executable_service.USAGE_KIND),
            "daily_limit": daily_ai_limit(settings, user),
        },
    }


@router.post("/builder/projects/{project_id}/build-executable",
             status_code=202)
def build_executable(project_id: int, payload: BuildIn, request: Request):
    """Enfileira o build real. macOS → 501 honesto; toolchain ausente →
    503 honesto (sem cobrar cota); sucesso → 202 + job com progresso."""
    user, project = _own_project(request, project_id)
    settings = get_settings(request)
    platform_name = payload.platform.strip().lower()
    if platform_name not in executable_service.PLATFORMS:
        raise HTTPException(
            status_code=422,
            detail="platform inválida. Use: windows, android ou macos.")
    if BUILDER_OVERRIDE is None:
        try:
            executable_service.require_toolchain(platform_name)
        except executable_service.ToolchainUnavailable as exc:
            status = 501 if platform_name == "macos" else 503
            raise HTTPException(status_code=status,
                                detail=exc.reason) from exc
    elif platform_name == "macos":
        raise HTTPException(
            status_code=501,
            detail=executable_service.MACOS_UNAVAILABLE_REASON)

    # Valida entrada (index.html) antes de cobrar cota.
    app_name = executable_service.sanitize_app_name(project["name"])
    try:
        files = executable_service.collect_project_files(settings, project_id)
        executable_service.ensure_entry(files, app_name)
    except executable_service.BuildError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc

    _quota_429(lambda: check_daily_kind_quota(
        settings, user, executable_service.USAGE_KIND,
        "builds de executável"))
    _quota_429(lambda: check_storage_quota(
        user, executable_service.ESTIMATED_OUTPUT_BYTES[platform_name]))

    job_payload = {
        "user_id": user["id"], "workspace_id": workspace_of(user),
        "project_id": project_id, "platform": platform_name,
        "app_name": app_name,
    }
    job_id = jobs_service.create_job(
        user["id"], workspace_of(user), executable_service.JOB_KIND,
        status="queued",
        detail=f"{platform_name}: {app_name}",
        payload=job_payload, project_id=project_id)
    record_usage(user["id"], workspace_of(user),
                 executable_service.USAGE_KIND, 1,
                 {"platform": platform_name, "project_id": project_id,
                  "job_id": job_id, "reserved": True})
    executable_service.spawn_build(
        settings, job_id, job_payload, builder_override=BUILDER_OVERRIDE)
    row = db.query_one("SELECT * FROM jobs WHERE id = ?", (job_id,))
    return _job_response(row)


@router.get("/builder/executable-jobs/{job_id}")
def get_executable_job(job_id: int, request: Request):
    _, row = _own_build_job(request, job_id)
    return _job_response(row)


@router.get("/builder/projects/{project_id}/executables")
def list_project_executables(project_id: int, request: Request):
    """Histórico de builds do projeto (seletor/download na tela)."""
    user, _ = _own_project(request, project_id)
    rows = db.query_all(
        "SELECT * FROM jobs WHERE user_id = ? AND project_id = ?"
        " AND kind = ? ORDER BY id DESC LIMIT 50",
        (user["id"], project_id, executable_service.JOB_KIND))
    return {"builds": [_job_response(r) for r in rows]}


@router.get("/builder/executable-jobs/{job_id}/download")
def download_executable(job_id: int, request: Request):
    user, row = _own_build_job(request, job_id)
    data = jobs_service.job_dict(row)
    if data["status"] != "completed" or not data.get("result"):
        raise HTTPException(
            status_code=409,
            detail="Build ainda não concluído; acompanhe o progresso do job.")
    result = data["result"]
    settings = get_settings(request)
    relative = result.get("_storage_path") or ""
    # Isolamento: o artefato vive sob executables/<dono>/ e o job já foi
    # filtrado pelo dono; valida o prefixo mesmo assim.
    if not relative.startswith(f"executables/{user['id']}/"):
        raise HTTPException(status_code=404, detail="Executável não encontrado.")
    target = settings.storage_dir / relative
    if not target.is_file():
        raise HTTPException(status_code=410,
                            detail="Executável não está mais no storage.")
    media_type = ("application/vnd.android.package-archive"
                  if result.get("platform") == "android"
                  else "application/vnd.microsoft.portable-executable")
    return FileResponse(
        target, media_type=media_type, filename=result["filename"],
        headers={"X-Sha256": result.get("sha256", ""),
                 "X-Build-Job-Id": str(job_id)})


# ---------------------------------------------------------------------------
# Download individual de arquivos (faltava: GET file só devolve JSON e
# upload binário não tinha como baixar senão pelo ZIP inteiro)
# ---------------------------------------------------------------------------

def _attachment(data: bytes, filename: str) -> Response:
    safe = re.sub(r'[^A-Za-z0-9._-]+', "-", filename).strip("-") or "arquivo"
    media_type = mimetypes.guess_type(safe)[0] or "application/octet-stream"
    return Response(
        content=data, media_type=media_type,
        headers={"Content-Disposition": f'attachment; filename="{safe}"'})


@router.get("/projects/{project_id}/files/{file_id}/download")
def download_project_file(project_id: int, file_id: int, request: Request):
    _own_project(request, project_id)
    row = db.query_one(
        "SELECT * FROM project_files WHERE id = ? AND project_id = ?",
        (file_id, project_id))
    if row is None:
        raise HTTPException(status_code=404, detail="Arquivo não encontrado.")
    settings = get_settings(request)
    if row["storage_path"]:
        target = settings.storage_dir / row["storage_path"]
        if not target.is_file():
            raise HTTPException(status_code=410,
                                detail="Arquivo não está mais no storage.")
        data = target.read_bytes()
    else:
        data = (row["content"] or "").encode("utf-8")
    return _attachment(data, Path(row["path"]).name)


@router.get("/projects/{project_id}/files/{file_id}/versions/{version_id}/download")
def download_file_version(project_id: int, file_id: int, version_id: int,
                          request: Request):
    _own_project(request, project_id)
    row = db.query_one(
        "SELECT * FROM file_versions WHERE id = ? AND project_id = ?"
        " AND file_id = ?",
        (version_id, project_id, file_id))
    if row is None:
        raise HTTPException(status_code=404, detail="Versão não encontrada.")
    settings = get_settings(request)
    if row["storage_path"]:
        target = settings.storage_dir / row["storage_path"]
        if not target.is_file():
            raise HTTPException(status_code=410,
                                detail="Versão não está mais no storage.")
        data = target.read_bytes()
    else:
        data = (row["content"] or "").encode("utf-8")
    return _attachment(data, Path(row["path"]).name)


@router.get("/projects/{project_id}/checkpoints/{checkpoint_id}/download")
def download_checkpoint(project_id: int, checkpoint_id: int,
                        request: Request):
    user, project = _own_project(request, project_id)
    row = db.query_one(
        "SELECT * FROM project_checkpoints WHERE id = ? AND project_id = ?"
        " AND owner_id = ?",
        (checkpoint_id, project_id, user["id"]))
    if row is None:
        raise HTTPException(status_code=404,
                            detail="Checkpoint não encontrado.")
    settings = get_settings(request)
    target = settings.storage_dir / row["storage_path"]
    if not target.is_file():
        raise HTTPException(status_code=410,
                            detail="Checkpoint não está mais no storage.")
    safe = re.sub(r"[^A-Za-z0-9._-]+", "-", project["name"]).strip("-") \
        or "projeto"
    return FileResponse(
        target, media_type="application/zip",
        filename=f"{safe}-checkpoint-{checkpoint_id}.zip")
