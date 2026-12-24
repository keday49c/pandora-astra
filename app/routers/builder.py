"""Builder v0.4 + capacidades + automações + preview isolado.

Fluxo de programação ponta a ponta: descrever → gerar projeto com
arquivos reais → editor (rotas de projects) → preview isolado (CSP
sandbox, origem opaca) → editar por prompt (checkpoint antes) ou
manualmente (versões) → baixar ZIP. Imagem (routers/images.py) e
executável (routers/executable.py) têm rotas próprias reais; aqui só
fica /capabilities com o estado real de cada capacidade.
"""
from __future__ import annotations

import asyncio
import json
import threading
import mimetypes
from pathlib import Path

from fastapi import APIRouter, HTTPException, Request
from fastapi.responses import Response, StreamingResponse
from pydantic import BaseModel, Field

from .. import db
from ..deps import current_user, get_settings, workspace_of
from ..security import now_iso
from ..services import automations as automations_service
from ..services import builder as builder_service
from ..services import design as design_service
from ..services import executable as executable_service
from ..services import image_gen as image_gen_service
from ..services import governor
from ..services import jobs as jobs_service
from ..services import media as media_service
from ..services import research as research_service
from ..services.quotas import (
    QuotaExceeded,
    check_daily_kind_quota,
    reserve_daily_kind,
    check_project_quota,
    check_storage_quota,
    daily_ai_limit,
    record_usage,
    used_today_kind, effective_plan_id)
from .artifacts import _markdown_to_html
from .projects import _create_checkpoint, _own_project, _project_dict

router = APIRouter(prefix="/api/v1", tags=["builder"])

class GenerateIn(BaseModel):
    kind: str = Field(default="site", max_length=20)  # site|code|game|game3d|document
    prompt: str = Field(min_length=3, max_length=4000)
    name: str = Field(default="", max_length=120)
    project_id: int | None = None
    conversation_id: int | None = None


class EditIn(BaseModel):
    prompt: str = Field(min_length=3, max_length=4000)


class AutomationIn(BaseModel):
    name: str = Field(min_length=1, max_length=160)
    project_id: int | None = None
    source_path: str | None = Field(default=None, max_length=200)
    artifact_id: int | None = None
    instruction: str = Field(default="", max_length=1000)
    schedule: str = Field(default="manual", max_length=20)


class AutomationPatch(BaseModel):
    name: str | None = Field(default=None, min_length=1, max_length=160)
    instruction: str | None = Field(default=None, max_length=1000)
    schedule: str | None = Field(default=None, max_length=20)
    enabled: bool | None = None


def _quota_429(fn) -> None:
    try:
        fn()
    except QuotaExceeded as exc:
        raise HTTPException(status_code=429, detail=exc.message) from exc


# ---------------------------------------------------------------------------
# Builder assíncrono (v0.4.1): a geração leva ~77s com IA real e estourava
# o proxy. Agora POST enfileira (202) e o trabalho roda em background com
# progresso por marcos reais persistido no job; o cliente acompanha por
# polling (GET /builder/jobs/{id}) ou SSE (GET /builder/jobs/{id}/stream).
# Cota: reservada ao enfileirar, reembolsada uma única vez em falha.
# ---------------------------------------------------------------------------

def _spawn(runner, settings, job_id: int, payload: dict) -> None:
    """Thread própria por job (loop asyncio dedicado): sobrevive ao fim da
    requisição HTTP e não bloqueia o event loop do servidor.

    Governor: fila adaptativa ``documents`` com teto próprio de 6 (o
    antigo semáforo fixo) — sob pressão de RAM o teto cai; timeout não
    trava o job (segue e fica contabilizado). Cota intacta."""
    def _target():
        with governor.slot("documents", settings.data_dir, timeout=300,
                           caller="builder_job", ceiling=6):
            asyncio.run(runner(settings, job_id, payload))
    threading.Thread(target=_target, daemon=True,
                     name=f"builder-job-{job_id}").start()


def _refund(job_id: int, user_id: int, workspace_id, reason: str) -> None:
    record_usage(user_id, workspace_id, "builder_generation_refund", -1,
                 {"job_id": job_id, "reason": reason[:200]})


def _job_response(row) -> dict:
    data = jobs_service.job_dict(row)
    data.pop("payload", None)  # payload é interno (retomada de fila)
    data["poll_url"] = f"/api/v1/builder/jobs/{data['id']}"
    data["stream_url"] = f"/api/v1/builder/jobs/{data['id']}/stream"
    return data


async def _run_generate(settings, job_id: int, payload: dict) -> None:
    user_id = payload["user_id"]
    workspace_id = payload["workspace_id"]
    kind = payload["kind"]
    gpu_asset = None
    cover_tmp = None
    cover_persisted = False
    if True:
        try:
            jobs_service.update_job(
                job_id, status="running", progress=10,
                stage="Preparando a geração")
            user = db.query_one("SELECT * FROM users WHERE id = ?", (user_id,))
            if user is None:
                raise RuntimeError("Usuário do job não existe mais.")
            jobs_service.update_job(
                job_id, progress=20,
                stage="Gerando com a Pandora Astra (GPT-6.3 Astra)"
                if settings.ai_configured else
                "Gerando com modelo estruturado (IA não configurada)")
            result = await builder_service.generate(
                settings, kind, payload["prompt"], payload.get("name", ""))
            jobs_service.update_job(job_id, progress=80,
                                    stage="Validando arquivos gerados")
            total = sum(len(f["content"].encode("utf-8"))
                        for f in result["files"])
            check_storage_quota(user, total)
            if kind in builder_service.GAME_KINDS:
                # Capa do jogo na GPU A10 (SDXL local), marcos 82-88
                # entre a geração e a gravação. Nunca trava/falha o
                # job: GPU ocupada/indisponível, timeout, cota de
                # imagem ou storage viram fallback procedural honesto
                # em gpu_asset, sem cobrar a cota de imagem.
                existing_cover = None
                if payload.get("project_id") is not None:
                    existing_cover = db.query_one(
                        "SELECT size_bytes FROM project_files"
                        " WHERE project_id = ? AND path = ?",
                        (payload["project_id"],
                         builder_service.COVER_PATH))
                gpu_asset, cover_tmp = builder_service.attempt_game_cover(
                    settings, user, workspace_id, job_id, kind,
                    payload["prompt"], result["name"],
                    text_total_bytes=total,
                    existing_cover_bytes=(
                        existing_cover["size_bytes"]
                        if existing_cover else 0),
                    progress_cb=lambda progress, stage:
                        jobs_service.update_job(
                            job_id, progress=progress, stage=stage))
                if cover_tmp is not None:
                    result["files"] = builder_service.inject_cover_overlay(
                        result["files"], result["name"])
            jobs_service.update_job(job_id, progress=90,
                                    stage="Gravando projeto e arquivos")
            now = now_iso()
            project_id = payload.get("project_id")
            if project_id is None:
                project_id = db.execute(
                    "INSERT INTO projects"
                    " (workspace_id, owner_id, name, description, kind,"
                    "  generation_source, created_at, updated_at)"
                    " VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
                    (workspace_id, user_id, result["name"],
                     payload["prompt"][:500], kind, result["source"],
                     now, now),
                )
            else:
                db.execute(
                    "UPDATE projects SET kind = ?, generation_source = ?,"
                    " updated_at = ? WHERE id = ?",
                    (kind, result["source"], now, project_id),
                )
            files = builder_service.write_project_files(
                settings, project_id, result["files"])
            if cover_tmp is not None:
                # Binário com storage_path: preview/ZIP/executável já
                # incluem; size_bytes conta na cota de storage.
                files.append(builder_service.write_binary_project_file(
                    settings, project_id, builder_service.COVER_PATH,
                    cover_tmp))
                cover_persisted = True
                cover_tmp = None
            if gpu_asset is not None:
                # Ledger detail da capa (sucesso e fallback), no mesmo
                # kind de detalhe dos jobs de imagem.
                record_usage(
                    user_id, workspace_id,
                    f"{image_gen_service.KIND}_detail", 0,
                    {"job_id": job_id, "project_id": project_id,
                     "source": "builder_game_cover", "kind": kind,
                     "gpu_asset": gpu_asset})
            artifact = None
            if kind == "document":
                doc = next(f for f in result["files"]
                           if f["path"].endswith(".md"))
                artifact_id = db.execute(
                    "INSERT INTO artifacts"
                    " (workspace_id, owner_id, project_id, conversation_id,"
                    "  type, name, content, storage_path, version,"
                    "  created_at, updated_at)"
                    " VALUES (?, ?, ?, ?, 'document', ?, ?, NULL, 1, ?, ?)",
                    (workspace_id, user_id, project_id,
                     payload.get("conversation_id"), result["name"],
                     doc["content"], now, now),
                )
                artifact = {"id": artifact_id, "name": result["name"],
                            "type": "document", "version": 1}
            record_usage(user_id, workspace_id, "builder_generation_detail", 0,
                         {"kind": kind, "source": result["source"],
                          "project_id": project_id, "job_id": job_id,
                          "usage": result["usage"],
                          "gpu_asset": gpu_asset})
            project_row = db.query_one(
                "SELECT * FROM projects WHERE id = ?", (project_id,))
            outcome = {
                "project": _project_dict(project_row),
                "kind": kind,
                "files": files,
                "artifact": artifact,
                "gpu_asset": gpu_asset,
                "preview_url": f"/api/v1/projects/{project_id}/preview/",
                "download_url": f"/api/v1/projects/{project_id}/download.zip",
                "editor_url": f"/api/v1/projects/{project_id}",
                "generation": {
                    "source": result["source"],
                    "model": (settings.azure_deployment
                              if result["source"] == "ai" else None),
                    "fallback_reason": result["fallback_reason"],
                    "usage": result["usage"],
                },
                "job_id": job_id,
            }
            jobs_service.finish_job(job_id, "completed",
                                    f"{kind} via {result['source']}",
                                    result=outcome, project_id=project_id)
        except Exception as exc:
            message = exc.message if isinstance(exc, QuotaExceeded) else str(exc)
            if cover_tmp is not None:
                cover_tmp.unlink(missing_ok=True)
            if jobs_service.finish_job(job_id, "failed", message[:300],
                                       error=message[:500]):
                _refund(job_id, user_id, workspace_id, message)
                if gpu_asset is not None \
                        and gpu_asset.get("status") == "generated" \
                        and not cover_persisted:
                    # Capa gerada mas não entregue no projeto: a cota
                    # de imagem volta (a do Builder já foi reembolsada
                    # acima), uma única vez (finish_job protege).
                    record_usage(
                        user_id, workspace_id,
                        f"{image_gen_service.KIND}_refund", -1,
                        {"job_id": job_id,
                         "source": "builder_game_cover",
                         "reason": message[:200]})


async def _run_edit(settings, job_id: int, payload: dict) -> None:
    user_id = payload["user_id"]
    workspace_id = payload["workspace_id"]
    project_id = payload["project_id"]
    if True:
        try:
            jobs_service.update_job(
                job_id, status="running", progress=10,
                stage="Checkpoint e preparação da edição")
            project = db.query_one(
                "SELECT * FROM projects WHERE id = ? AND owner_id = ?",
                (project_id, user_id))
            if project is None:
                raise RuntimeError("Projeto não encontrado.")
            current = builder_service.current_text_files(project_id)
            if not current:
                raise RuntimeError(
                    "Projeto sem arquivos de texto para editar.")
            kind = project["kind"] if project["kind"] in builder_service.KINDS else "site"
            jobs_service.update_job(
                job_id, progress=20,
                stage="Editando com a Pandora Astra (GPT-6.3 Astra)"
                if settings.ai_configured else
                "Editando com modelo estruturado (IA não configurada)")
            result = await builder_service.generate(
                settings, kind, payload["prompt"], project["name"],
                current_files=current)
            jobs_service.update_job(job_id, progress=80,
                                    stage="Validando arquivos gerados")
            jobs_service.update_job(job_id, progress=90,
                                    stage="Gravando arquivos editados")
            files = builder_service.write_project_files(
                settings, project_id, result["files"])
            db.execute(
                "UPDATE projects SET generation_source = ? WHERE id = ?",
                (result["source"], project_id))
            record_usage(user_id, workspace_id, "builder_generation_detail", 0,
                         {"kind": kind, "source": result["source"],
                          "project_id": project_id, "edit": True,
                          "job_id": job_id, "usage": result["usage"]})
            project_row = db.query_one(
                "SELECT * FROM projects WHERE id = ?", (project_id,))
            outcome = {
                "project": _project_dict(project_row),
                "files": files,
                "checkpoint": payload.get("checkpoint"),
                "preview_url": f"/api/v1/projects/{project_id}/preview/",
                "download_url": f"/api/v1/projects/{project_id}/download.zip",
                "generation": {
                    "source": result["source"],
                    "model": (settings.azure_deployment
                              if result["source"] == "ai" else None),
                    "fallback_reason": result["fallback_reason"],
                    "usage": result["usage"],
                },
                "job_id": job_id,
            }
            jobs_service.finish_job(job_id, "completed",
                                    f"edição via {result['source']}",
                                    result=outcome, project_id=project_id)
        except Exception as exc:
            message = exc.message if isinstance(exc, QuotaExceeded) else str(exc)
            if jobs_service.finish_job(job_id, "failed", message[:300],
                                       error=message[:500]):
                _refund(job_id, user_id, workspace_id, message)


def resume_pending_jobs(settings) -> dict:
    """Na subida do app: retoma jobs 'queued' e encerra 'running' órfãos
    (restart no meio da geração) com reembolso de cota."""
    resumed = refunded = 0
    for row in db.query_all(
            "SELECT * FROM jobs WHERE kind IN ('builder_generate',"
            " 'builder_edit') AND status = 'running'"):
        if jobs_service.finish_job(
                row["id"], "failed", "interrompido por restart",
                error="A geração foi interrompida por reinício do "
                      "servidor. Sua cota foi reembolsada; tente de novo."):
            _refund(row["id"], row["user_id"], row["workspace_id"],
                    "restart")
            refunded += 1
    for row in db.query_all(
            "SELECT * FROM jobs WHERE kind IN ('builder_generate',"
            " 'builder_edit') AND status = 'queued' ORDER BY id"):
        payload = jobs_service.job_dict(row).get("payload")
        if not payload:
            if jobs_service.finish_job(row["id"], "failed", "sem payload",
                                       error="Job sem dados para retomar."):
                _refund(row["id"], row["user_id"], row["workspace_id"],
                        "sem payload")
                refunded += 1
            continue
        runner = _run_generate if row["kind"] == "builder_generate" else _run_edit
        _spawn(runner, settings, row["id"], payload)
        resumed += 1
    return {"resumed": resumed, "refunded": refunded}


@router.post("/builder/generate", status_code=202)
async def builder_generate(payload: GenerateIn, request: Request):
    """Enfileira a geração (site/code/game/game3d/document) e responde na hora.

    Acompanhe em GET /api/v1/builder/jobs/{job_id} ou .../stream (SSE).
    """
    user = current_user(request)
    settings = get_settings(request)
    kind = payload.kind.strip().lower()
    if kind not in builder_service.KINDS:
        raise HTTPException(
            status_code=422,
            detail=f"kind inválido. Use: {', '.join(builder_service.KINDS)}.")
    _quota_429(lambda: reserve_daily_kind(
        settings, user, workspace_of(user), "builder_generation",
        "gerações do Builder", {"kind": kind, "reserved": True}))
    project_id = None
    if payload.project_id is not None:
        _, project = _own_project(request, payload.project_id)
        project_id = project["id"]
    else:
        _quota_429(lambda: check_project_quota(user))
    if payload.conversation_id is not None and db.query_one(
            "SELECT id FROM conversations WHERE id = ? AND owner_id = ?",
            (payload.conversation_id, user["id"])) is None:
        raise HTTPException(status_code=404, detail="Conversa não encontrada.")

    job_payload = {
        "user_id": user["id"], "workspace_id": workspace_of(user),
        "kind": kind, "prompt": payload.prompt.strip(),
        "name": payload.name.strip(), "project_id": project_id,
        "conversation_id": payload.conversation_id,
    }
    job_id = jobs_service.create_job(
        user["id"], workspace_of(user), "builder_generate",
        status="queued", detail=f"{kind}: {payload.prompt[:80]}",
        payload=job_payload, project_id=project_id)
    # Cota já reservada atomicamente acima; falha reembolsa.
    _spawn(_run_generate, settings, job_id, job_payload)
    row = db.query_one("SELECT * FROM jobs WHERE id = ?", (job_id,))
    return _job_response(row)


@router.post("/builder/projects/{project_id}/edit", status_code=202)
async def builder_edit(project_id: int, payload: EditIn, request: Request):
    """Enfileira edição por prompt (checkpoint ANTES, na hora)."""
    user, project = _own_project(request, project_id)
    settings = get_settings(request)
    _quota_429(lambda: reserve_daily_kind(
        settings, user, workspace_of(user), "builder_generation",
        "gerações do Builder", {"kind": "edit", "reserved": True}))
    if not builder_service.current_text_files(project_id):
        raise HTTPException(
            status_code=422,
            detail="Projeto sem arquivos de texto para editar.")
    checkpoint = _create_checkpoint(
        settings, user, project_id,
        f"Antes da edição: {payload.prompt.strip()[:60]}",
        "Checkpoint automático antes de editar por prompt.")
    job_payload = {
        "user_id": user["id"], "workspace_id": workspace_of(user),
        "project_id": project_id, "prompt": payload.prompt.strip(),
        "checkpoint": checkpoint,
    }
    job_id = jobs_service.create_job(
        user["id"], workspace_of(user), "builder_edit",
        status="queued", detail=f"Projeto {project_id}: {payload.prompt[:80]}",
        payload=job_payload, project_id=project_id)
    _spawn(_run_edit, settings, job_id, job_payload)
    row = db.query_one("SELECT * FROM jobs WHERE id = ?", (job_id,))
    return _job_response(row)


def _own_job(request: Request, job_id: int):
    user = current_user(request)
    row = db.query_one(
        "SELECT * FROM jobs WHERE id = ? AND user_id = ?",
        (job_id, user["id"]))
    if row is None:
        raise HTTPException(status_code=404, detail="Job não encontrado.")
    return row


@router.get("/builder/jobs")
def list_builder_jobs(request: Request):
    user = current_user(request)
    rows = db.query_all(
        "SELECT * FROM jobs WHERE user_id = ? AND kind IN"
        " ('builder_generate', 'builder_edit') ORDER BY id DESC LIMIT 50",
        (user["id"],))
    return {"jobs": [_job_response(r) for r in rows]}


@router.get("/builder/jobs/{job_id}")
def get_builder_job(job_id: int, request: Request):
    return _job_response(_own_job(request, job_id))


@router.get("/builder/jobs/{job_id}/stream")
async def stream_builder_job(job_id: int, request: Request):
    """SSE: emite o job a cada mudança de etapa/progresso até o fim."""
    _own_job(request, job_id)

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


# ---------------------------------------------------------------------------
# Preview isolado (executa o site/jogo sem acesso à origem da plataforma)
# ---------------------------------------------------------------------------

_PREVIEW_HEADERS = {
    # sandbox sem allow-same-origin = origem opaca: o código gerado roda,
    # mas não lê cookies/localStorage nem chama a API como o usuário.
    "Content-Security-Policy": (
        "sandbox allow-scripts; default-src 'self' data: blob:; "
        "script-src 'unsafe-inline' 'self' https://cdn.jsdelivr.net; "
        "style-src 'unsafe-inline' 'self'; img-src 'self' data: blob:; "
        "media-src 'self' data: blob:; connect-src 'none'; "
        "form-action 'none'; base-uri 'none'"),
    "X-Content-Type-Options": "nosniff",
    "Cache-Control": "no-store",
}


@router.get("/projects/{project_id}/preview/")
@router.get("/projects/{project_id}/preview/{path:path}")
def project_preview(project_id: int, request: Request, path: str = ""):
    _own_project(request, project_id)
    settings = get_settings(request)
    clean = (path or "index.html").strip().lstrip("/")
    if not clean or ".." in clean.split("/"):
        raise HTTPException(status_code=422, detail="Caminho inválido.")
    row = db.query_one(
        "SELECT * FROM project_files WHERE project_id = ? AND path = ?",
        (project_id, clean))
    if row is None and clean == "index.html":
        # Projeto de documento: preview renderiza o Markdown como HTML.
        doc = db.query_one(
            "SELECT * FROM project_files WHERE project_id = ?"
            " AND path LIKE '%.md' AND content IS NOT NULL"
            " AND path != 'README.md' ORDER BY path LIMIT 1",
            (project_id,))
        if doc is not None:
            return Response(
                content=_markdown_to_html(
                    doc["content"] or "", doc["path"]).encode("utf-8"),
                media_type="text/html; charset=utf-8",
                headers=dict(_PREVIEW_HEADERS))
    if row is None:
        raise HTTPException(
            status_code=404,
            detail=f"Arquivo '{clean}' não existe neste projeto.")
    if row["storage_path"]:
        target = settings.storage_dir / row["storage_path"]
        if not target.is_file():
            raise HTTPException(status_code=410,
                                detail="Arquivo não está mais no storage.")
        content = target.read_bytes()
    else:
        content = (row["content"] or "").encode("utf-8")
    media_type = mimetypes.guess_type(clean)[0] or "application/octet-stream"
    if media_type.startswith("text/") or media_type in (
            "application/javascript", "application/json", "image/svg+xml"):
        media_type += "; charset=utf-8"
    return Response(content=content, media_type=media_type,
                    headers=dict(_PREVIEW_HEADERS))


# ---------------------------------------------------------------------------
# Capacidades (o frontend liga/desliga atalhos por esta rota)
# ---------------------------------------------------------------------------

@router.get("/capabilities")
def capabilities(request: Request):
    user = current_user(request)
    settings = get_settings(request)
    ai_on = settings.ai_configured
    generation_note = (
        "Geração via IA real (GPT-6.3 Astra/Azure); se a IA falhar, "
        "template estruturado rotulado."
        if ai_on else
        "IA não configurada neste ambiente: geração por template "
        "estruturado rotulado até a IA ser configurada."
    )
    limit = daily_ai_limit(settings, user)
    image_state = image_gen_service.availability(settings)
    _q = db.query_one(
        "SELECT COUNT(*) AS n FROM jobs WHERE kind = ?"
        " AND status IN ('queued', 'running')", (image_gen_service.KIND,))
    image_queue = int(_q["n"]) if _q else 0
    platforms = executable_service.toolchain_status()
    media_caps = media_service.capabilities()
    web = research_service.web_status()
    import os as _os
    mfa_configured = bool(_os.environ.get("PANDORA_MFA_ENCRYPTION_KEY"))
    backup_configured = bool(_os.environ.get("PANDORA_BACKUP_KEY"))
    caps = [
        {"id": "chat", "name": "Conversar", "status":
            "available" if ai_on else "unavailable",
         "endpoint": "/api/v1/chat/conversations/{id}/stream",
         "method": "POST",
         "description": "Chat com a Pandora Astra (GPT-6.3 Astra via Azure).",
         "reason": None if ai_on else "IA não configurada neste ambiente."},
        {"id": "programming", "name": "Programação", "status": "available",
         "endpoint": "/api/v1/builder/generate", "method": "POST",
         "kind": "code",
         "description": "Descrever → programa web com arquivos reais → "
                        "editor → preview isolado → editar por prompt/"
                        "manual → ZIP.",
         "reason": generation_note},
        {"id": "openhands", "name": "OpenHands", "status": "available",
         "endpoint": "/api/v1/openhands/sessions", "method": "POST",
         "description": "Painel de programação com sessões e chat "
                        "próprios: descrever → arquivos → árvore/editor "
                        "→ preview isolado → checkpoint/edição por "
                        "prompt → ZIP → executável (.exe/.apk), com "
                        "progresso real, logs e terminal somente "
                        "leitura. Mesmo motor e mesma cota do Builder.",
         "reason": generation_note},
        {"id": "site_builder", "name": "Criar site", "status": "available",
         "endpoint": "/api/v1/builder/generate", "method": "POST",
         "kind": "site",
         "description": "Site completo com preview e ZIP.",
         "reason": generation_note},
        {"id": "game_2d", "name": "Criar jogo 2D", "status": "available",
         "endpoint": "/api/v1/builder/generate", "method": "POST",
         "kind": "game",
         "description": "Jogo Canvas/JS jogável no preview, com capa "
                        "assets/capa.png gerada na GPU A10 (SDXL local) "
                        "quando GPU e cota de imagem permitem; sem "
                        "isso, visual procedural sem travar a criação.",
         "reason": generation_note},
        {"id": "game_3d", "name": "Criar jogo 3D", "status": "available",
         "endpoint": "/api/v1/builder/generate", "method": "POST",
         "kind": "game3d",
         "description": "Jogo 3D Three.js/WebGL jogável no preview "
                        "(teclado, mouse e toque), com HUD, objetivo e "
                        "pontuação, e capa assets/capa.png gerada na "
                        "GPU A10 (SDXL local) quando GPU e cota de "
                        "imagem permitem; sem isso, visual procedural "
                        "sem travar a criação.",
         "reason": generation_note},
        {"id": "document", "name": "Escrever documento",
         "status": "available", "endpoint": "/api/v1/builder/generate",
         "method": "POST", "kind": "document",
         "description": "Documento editável no projeto/artefato, "
                        "exportável em Markdown/texto/HTML.",
         "reason": generation_note},
        {"id": "automation", "name": "Automação", "status": "available",
         "endpoint": "/api/v1/automations", "method": "POST",
         "description": "Resumo/relatório de documento do projeto, "
                        "manual ou agendado (daily/weekly), com run e "
                        "resultado persistidos.",
         "reason": None},
        {"id": "image", "name": "Gerar imagem",
         "status": "available" if image_state["available"] else "unavailable",
         "endpoint": "/api/v1/images/generate", "method": "POST",
         "description": "Imagem PNG real gerada localmente (SDXL na GPU "
                        "da VM), com fila e progresso.",
         "reason": image_state["reason"],
         "queue": {"waiting_or_running": image_queue, "concurrency": 1},
         "stage": ("fila GPU (1 por vez); acompanhe pelo polling do job"
                   if image_state["available"] else
                   "aguardando modelo SDXL/python torch na VM")},
        {"id": "executable_build", "name": "Gerar executável",
         "status": ("available" if any(
             v.get("available") for v in platforms.values())
             else "unavailable"),
         "endpoint": "/api/v1/builder/projects/{id}/build-executable",
         "method": "POST",
         "description": "Build real do projeto: Windows .exe "
                        "(PyInstaller), Android .apk conforme toolchain; "
                        "macOS .app indisponível sem Mac.",
         "reason": None if any(v.get("available")
                               for v in platforms.values()) else
                   "; ".join(f"{k}: {v.get('reason')}"
                             for k, v in platforms.items()
                             if not v.get("available")),
         "platforms": platforms,
         "stage": "build assíncrono com progresso e download do arquivo"},
        {"id": "video", "name": "Criar vídeo",
         "status": "available" if media_caps["video"]["available"]
                   else "unavailable",
         "endpoint": "/api/v1/media/video", "method": "POST",
         "description": "Vídeo MP4 real montado com ffmpeg a partir de "
                        "slides/legendas (e narração opcional).",
         "reason": media_caps["video"]["reason"],
         "stage": "job assíncrono com progresso e download do MP4"},
        {"id": "voice", "name": "Voz (texto para fala)",
         "status": "available" if media_caps["tts"]["available"]
                   else "unavailable",
         "endpoint": "/api/v1/media/tts", "method": "POST",
         "description": "Texto vira áudio WAV real (voz do servidor).",
         "reason": media_caps["tts"]["reason"],
         "provider": media_caps["tts"]["provider"]},
        {"id": "transcribe", "name": "Transcrever áudio",
         "status": "available" if media_caps["transcribe"]["available"]
                   else "unavailable",
         "endpoint": "/api/v1/media/transcribe", "method": "POST",
         "description": "Áudio enviado vira texto.",
         "reason": media_caps["transcribe"]["reason"],
         "stage": ("provedor local ativo" if
                   media_caps["transcribe"]["available"] else
                   "fila: instalar/provar whisper local na VM; até lá a "
                   "rota responde 503 honesto sem cobrar cota")},
        {"id": "design", "name": "Canvas / Design", "status": "available",
         "endpoint": "/api/v1/design/designs", "method": "POST",
         "description": "Editor visual de designs e brand kits, com "
                        "exportação PNG/SVG/PDF.",
         "reason": None if design_service._pillow() is not None else
                   "PNG/JPG/WEBP indisponíveis sem Pillow no servidor; "
                   "SVG/PDF seguem reais.",
         "editor_url": "/assets/canvas-editor.html"},
        {"id": "music", "name": "Música", "status": "available",
         "endpoint": "/api/v1/music/generate", "method": "POST",
         "description": "Composição procedural gerada por código em "
                        "WAV (não é IA generativa).",
         "reason": None},
        {"id": "studio3d", "name": "Estúdio 3D", "status": "available",
         "endpoint": "/api/v1/studio3d/scenes", "method": "POST",
         "description": "Cenas 3D editáveis com exportação GLTF/OBJ.",
         "reason": None, "editor_url": "/assets/estudio-3d.html"},
        {"id": "research", "name": "Pesquisa", "status": "available",
         "endpoint": "/api/v1/research/report", "method": "POST",
         "description": "Pesquisa documental nos seus projetos, "
                        "artefatos e memórias, com relatório e fontes.",
         "reason": None if web["configured"] else web["message"],
         "web": web},
        {"id": "flow", "name": "Flow / Agentes", "status": "available",
         "endpoint": "/api/v1/flows", "method": "POST",
         "description": "Fluxos multi-etapa (IA, documento, condição, "
                        "espera, automação) manuais ou agendados.",
         "reason": None if ai_on else
                   "Nós de IA indisponíveis sem IA configurada; nós de "
                   "documento/condição/espera funcionam."},
        {"id": "office", "name": "Exportar Office", "status": "available",
         "endpoint": "/api/v1/office/export", "method": "POST",
         "description": "Exportar artefato/projeto/documento para DOCX, "
                        "XLSX, PPTX, PDF ou CSV.",
         "reason": None},
        {"id": "prompt_library", "name": "Biblioteca de prompts",
         "status": "available", "endpoint": "/api/v1/office/prompts",
         "method": "GET",
         "description": "Prompts salvos, categorias, favoritos e uso.",
         "reason": None},
        {"id": "workspaces", "name": "Workspaces", "status": "available",
         "endpoint": "/api/v1/workspaces", "method": "GET",
         "description": "Multi-workspace com workspace ativo persistido "
                        "e command palette (Ctrl+K).",
         "reason": None},
        {"id": "local_ai", "name": "IA local", "status": "available",
         "endpoint": "/api/v1/local-ai", "method": "GET",
         "description": "Endpoint de IA do próprio usuário "
                        "(Ollama/LM Studio); chave nunca armazenada.",
         "reason": None,
         "stage": "depende do servidor local do usuário estar no ar"},
        {"id": "extensions", "name": "Extensões", "status": "available",
         "endpoint": "/api/v1/extensions", "method": "GET",
         "description": "Extensões declarativas com permissões "
                        "aprovadas pelo usuário.",
         "reason": None},
        {"id": "quality", "name": "Qualidade e performance",
         "status": "available", "endpoint": "/api/v1/quality/checks",
         "method": "GET",
         "description": "Quality Engine, Performance Lab e "
                        "observabilidade (OWNER).",
         "reason": None},
        {"id": "mfa", "name": "MFA do OWNER",
         "status": "available" if mfa_configured else "unavailable",
         "endpoint": "/api/v1/auth/mfa/status", "method": "GET",
         "description": "TOTP + códigos de recuperação; só exige "
                        "código de quem ativou.",
         "reason": None if mfa_configured else
                   "Chave PANDORA_MFA_ENCRYPTION_KEY não configurada no "
                   "servidor; setup responde 503 honesto.",
         "stage": "ativação é escolha do OWNER na tela de Segurança"},
        {"id": "backup", "name": "Backup criptografado",
         "status": "available" if backup_configured else "unavailable",
         "endpoint": "/api/v1/admin/backup/status", "method": "GET",
         "description": "Backup SQLite+storage criptografado na "
                        "própria VM (F:\\PandoraAstra\\backups-agendados), "
                        "diário, com retenção e restore testado.",
         "reason": None if backup_configured else
                   "Chave de backup ainda não configurada no servidor.",
         "stage": "backup diário na própria VM, retenção de 14 cópias"},
        {"id": "notifications", "name": "Notificações",
         "status": "available", "endpoint": "/api/v1/notifications",
         "method": "GET",
         "description": "Avisos de jobs, assinatura e sistema, com "
                        "contador de não lidas e preferências.",
         "reason": None},
    ]
    return {
        "ai": {
            "configured": ai_on,
            "identity": "Pandora Astra, a plataforma do David, modelo "
                        "GPT-6.3 Astra via Microsoft Azure",
            "deployment": settings.azure_deployment or None,
        },
        "capabilities": caps,
        "quotas": {
            "daily_limit_per_kind": limit,
            "builder_generations_today": used_today_kind(
                user["id"], "builder_generation"),
            "automation_runs_today": used_today_kind(
                user["id"], "automation_run"),
            "plan_id": effective_plan_id(user),
        },
    }


# ---------------------------------------------------------------------------
# Automações (CRUD + run manual + run-due agendado)
# ---------------------------------------------------------------------------

def _own_automation(request: Request, automation_id: int):
    user = current_user(request)
    row = db.query_one(
        "SELECT * FROM automations WHERE id = ? AND owner_id = ?",
        (automation_id, user["id"]))
    if row is None:
        raise HTTPException(status_code=404, detail="Automação não encontrada.")
    return user, row


def _validate_automation_source(user, payload: AutomationIn) -> None:
    if payload.schedule not in automations_service.SCHEDULES:
        raise HTTPException(
            status_code=422,
            detail="schedule inválido. Use manual, daily ou weekly.")
    if payload.artifact_id is not None:
        if db.query_one(
                "SELECT id FROM artifacts WHERE id = ? AND owner_id = ?",
                (payload.artifact_id, user["id"])) is None:
            raise HTTPException(status_code=404,
                                detail="Artefato não encontrado.")
        return
    if payload.project_id is None or not payload.source_path:
        raise HTTPException(
            status_code=422,
            detail="Informe artifact_id ou project_id + source_path "
                   "(documento do projeto).")
    if db.query_one(
            "SELECT id FROM projects WHERE id = ? AND owner_id = ?",
            (payload.project_id, user["id"])) is None:
        raise HTTPException(status_code=404, detail="Projeto não encontrado.")
    if db.query_one(
            "SELECT id FROM project_files WHERE project_id = ? AND path = ?"
            " AND content IS NOT NULL",
            (payload.project_id, payload.source_path)) is None:
        raise HTTPException(
            status_code=404,
            detail=f"Arquivo de texto '{payload.source_path}' não existe "
                   "neste projeto.")


@router.post("/automations", status_code=201)
def create_automation(payload: AutomationIn, request: Request):
    user = current_user(request)
    _validate_automation_source(user, payload)
    now = now_iso()
    automation_id = db.execute(
        "INSERT INTO automations"
        " (workspace_id, owner_id, project_id, name, kind, source_path,"
        "  artifact_id, instruction, schedule, enabled, next_run_at,"
        "  created_at, updated_at)"
        " VALUES (?, ?, ?, ?, 'document_summary', ?, ?, ?, ?, 1, ?, ?, ?)",
        (workspace_of(user), user["id"], payload.project_id,
         payload.name.strip(), payload.source_path, payload.artifact_id,
         payload.instruction.strip(), payload.schedule,
         automations_service.next_run(payload.schedule), now, now),
    )
    row = db.query_one("SELECT * FROM automations WHERE id = ?",
                       (automation_id,))
    return {"automation": automations_service.automation_dict(row)}


@router.get("/automations")
def list_automations(request: Request):
    user = current_user(request)
    rows = db.query_all(
        "SELECT * FROM automations WHERE owner_id = ? ORDER BY id DESC",
        (user["id"],))
    return {"automations": [automations_service.automation_dict(r)
                             for r in rows]}


@router.get("/automations/{automation_id}")
def get_automation(automation_id: int, request: Request):
    _, row = _own_automation(request, automation_id)
    runs = db.query_all(
        "SELECT * FROM automation_runs WHERE automation_id = ?"
        " ORDER BY id DESC LIMIT 20", (automation_id,))
    return {"automation": automations_service.automation_dict(row),
            "runs": [automations_service.run_dict(r) for r in runs]}


@router.patch("/automations/{automation_id}")
def patch_automation(automation_id: int, payload: AutomationPatch,
                     request: Request):
    _, row = _own_automation(request, automation_id)
    schedule = payload.schedule or row["schedule"]
    if schedule not in automations_service.SCHEDULES:
        raise HTTPException(status_code=422, detail="schedule inválido.")
    enabled = row["enabled"] if payload.enabled is None else (
        1 if payload.enabled else 0)
    next_run_at = row["next_run_at"]
    if payload.schedule is not None:
        next_run_at = automations_service.next_run(schedule)
    db.execute(
        "UPDATE automations SET name = ?, instruction = ?, schedule = ?,"
        " enabled = ?, next_run_at = ?, updated_at = ? WHERE id = ?",
        (payload.name.strip() if payload.name else row["name"],
         payload.instruction.strip() if payload.instruction is not None
         else row["instruction"],
         schedule, enabled, next_run_at, now_iso(), automation_id),
    )
    updated = db.query_one("SELECT * FROM automations WHERE id = ?",
                           (automation_id,))
    return {"automation": automations_service.automation_dict(updated)}


@router.delete("/automations/{automation_id}")
def delete_automation(automation_id: int, request: Request):
    user, _ = _own_automation(request, automation_id)
    db.execute("DELETE FROM automation_runs WHERE automation_id = ?",
               (automation_id,))
    db.execute("DELETE FROM automations WHERE id = ? AND owner_id = ?",
               (automation_id, user["id"]))
    return {"ok": True}


@router.post("/automations/{automation_id}/run")
async def run_automation_now(automation_id: int, request: Request):
    user, row = _own_automation(request, automation_id)
    if not row["enabled"]:
        raise HTTPException(status_code=409, detail="Automação desativada.")
    try:
        run = await automations_service.run_automation(
            get_settings(request), row, user, trigger="manual")
    except QuotaExceeded as exc:
        raise HTTPException(status_code=429, detail=exc.message) from exc
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    return {"run": run}


@router.post("/automations/run-due")
async def run_due_automations(request: Request):
    """Executa as automações agendadas vencidas do usuário (prova/manual).

    Em produção o agendador em segundo plano faz isso sozinho a cada
    minuto (PANDORA_AUTOMATION_SCHEDULER=1).
    """
    user = current_user(request)
    results = await automations_service.run_due(
        get_settings(request), owner_id=user["id"])
    return {"ran": results, "count": len(results)}
