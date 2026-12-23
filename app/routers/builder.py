"""Builder v0.4 + capacidades + automações + preview isolado.

Fluxo de programação ponta a ponta: descrever → gerar projeto com
arquivos reais → editor (rotas de projects) → preview isolado (CSP
sandbox, origem opaca) → editar por prompt (checkpoint antes) ou
manualmente (versões) → baixar ZIP. Executável e imagem: honestamente
"em breve" (501/503 com motivo), sem botão fictício.
"""
from __future__ import annotations

import mimetypes
from pathlib import Path

from fastapi import APIRouter, HTTPException, Request
from fastapi.responses import Response
from pydantic import BaseModel, Field

from .. import db
from ..deps import current_user, get_settings, workspace_of
from ..security import now_iso
from ..services import automations as automations_service
from ..services import builder as builder_service
from ..services import jobs as jobs_service
from ..services.quotas import (
    QuotaExceeded,
    check_daily_kind_quota,
    check_project_quota,
    check_storage_quota,
    daily_ai_limit,
    record_usage,
    used_today_kind,
)
from .artifacts import _markdown_to_html
from .projects import _create_checkpoint, _own_project, _project_dict

router = APIRouter(prefix="/api/v1", tags=["builder"])

IMAGE_UNAVAILABLE_REASON = (
    "Geração de imagem ainda não está ativa: não há deployment de imagem "
    "configurado no Azure desta plataforma nem modelo local provado na "
    "GPU da VM. Para ativar: implantar um modelo de imagem no Azure "
    "(AZURE_IMAGE_DEPLOYMENT) ou instalar/provar um modelo local na A10, "
    "gerar uma imagem real de prova e só então ligar o atalho."
)
EXECUTABLE_UNAVAILABLE_REASON = (
    "Build de executável (.exe/APK/.app) ainda não está ativo: é a etapa "
    "de builds do plano. Hoje o projeto gerado roda no preview e baixa "
    "em ZIP com os arquivos reais."
)


class GenerateIn(BaseModel):
    kind: str = Field(default="site", max_length=20)  # site|code|game|document
    prompt: str = Field(min_length=3, max_length=4000)
    name: str = Field(default="", max_length=120)
    project_id: int | None = None
    conversation_id: int | None = None


class EditIn(BaseModel):
    prompt: str = Field(min_length=3, max_length=4000)


class ImageIn(BaseModel):
    prompt: str = Field(min_length=1, max_length=2000)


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


@router.post("/builder/generate", status_code=201)
async def builder_generate(payload: GenerateIn, request: Request):
    """Descreve → projeto real com arquivos (site/code/game/document)."""
    user = current_user(request)
    settings = get_settings(request)
    kind = payload.kind.strip().lower()
    if kind not in builder_service.KINDS:
        raise HTTPException(
            status_code=422,
            detail=f"kind inválido. Use: {', '.join(builder_service.KINDS)}.")
    _quota_429(lambda: check_daily_kind_quota(
        settings, user, "builder_generation", "gerações do Builder"))

    project = None
    if payload.project_id is not None:
        _, project = _own_project(request, payload.project_id)
    else:
        _quota_429(lambda: check_project_quota(user))
    if payload.conversation_id is not None and db.query_one(
            "SELECT id FROM conversations WHERE id = ? AND owner_id = ?",
            (payload.conversation_id, user["id"])) is None:
        raise HTTPException(status_code=404, detail="Conversa não encontrada.")

    job_id = jobs_service.create_job(
        user["id"], workspace_of(user), "builder_generate",
        detail=f"{kind}: {payload.prompt[:80]}")
    try:
        result = await builder_service.generate(
            settings, kind, payload.prompt.strip(), payload.name.strip())
        total = sum(len(f["content"].encode("utf-8"))
                    for f in result["files"])
        _quota_429(lambda: check_storage_quota(user, total))
        now = now_iso()
        if project is None:
            project_id = db.execute(
                "INSERT INTO projects"
                " (workspace_id, owner_id, name, description, kind,"
                "  generation_source, created_at, updated_at)"
                " VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
                (workspace_of(user), user["id"], result["name"],
                 payload.prompt.strip()[:500], kind, result["source"],
                 now, now),
            )
        else:
            project_id = project["id"]
            db.execute(
                "UPDATE projects SET kind = ?, generation_source = ?,"
                " updated_at = ? WHERE id = ?",
                (kind, result["source"], now, project_id),
            )
        files = builder_service.write_project_files(
            settings, project_id, result["files"])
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
                (workspace_of(user), user["id"], project_id,
                 payload.conversation_id, result["name"],
                 doc["content"], now, now),
            )
            artifact = {"id": artifact_id, "name": result["name"],
                        "type": "document", "version": 1}
        record_usage(user["id"], workspace_of(user), "builder_generation", 1,
                     {"kind": kind, "source": result["source"],
                      "project_id": project_id, "usage": result["usage"]})
        jobs_service.finish_job(job_id, "completed",
                                f"{kind} via {result['source']}")
    except HTTPException:
        jobs_service.finish_job(job_id, "failed", "cota/validação")
        raise
    except Exception as exc:
        jobs_service.finish_job(job_id, "failed", str(exc)[:300])
        raise HTTPException(status_code=500,
                            detail=f"Falha ao gerar: {exc}") from exc

    project_row = db.query_one("SELECT * FROM projects WHERE id = ?",
                               (project_id,))
    return {
        "project": _project_dict(project_row),
        "kind": kind,
        "files": files,
        "artifact": artifact,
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


@router.post("/builder/projects/{project_id}/edit")
async def builder_edit(project_id: int, payload: EditIn, request: Request):
    """Editar por prompt: checkpoint do estado atual ANTES de alterar."""
    user, project = _own_project(request, project_id)
    settings = get_settings(request)
    _quota_429(lambda: check_daily_kind_quota(
        settings, user, "builder_generation", "gerações do Builder"))
    current = builder_service.current_text_files(project_id)
    if not current:
        raise HTTPException(
            status_code=422,
            detail="Projeto sem arquivos de texto para editar.")
    kind = project["kind"] if project["kind"] in builder_service.KINDS else "site"
    checkpoint = _create_checkpoint(
        settings, user, project_id,
        f"Antes da edição: {payload.prompt.strip()[:60]}",
        "Checkpoint automático antes de editar por prompt.")
    job_id = jobs_service.create_job(
        user["id"], workspace_of(user), "builder_edit",
        detail=f"Projeto {project_id}: {payload.prompt[:80]}")
    try:
        result = await builder_service.generate(
            settings, kind, payload.prompt.strip(), project["name"],
            current_files=current)
        files = builder_service.write_project_files(
            settings, project_id, result["files"])
        db.execute(
            "UPDATE projects SET generation_source = ? WHERE id = ?",
            (result["source"], project_id))
        record_usage(user["id"], workspace_of(user), "builder_generation", 1,
                     {"kind": kind, "source": result["source"],
                      "project_id": project_id, "edit": True,
                      "usage": result["usage"]})
        jobs_service.finish_job(job_id, "completed",
                                f"edição via {result['source']}")
    except Exception as exc:
        jobs_service.finish_job(job_id, "failed", str(exc)[:300])
        raise HTTPException(status_code=500,
                            detail=f"Falha ao editar: {exc}") from exc
    project_row = db.query_one("SELECT * FROM projects WHERE id = ?",
                               (project_id,))
    return {
        "project": _project_dict(project_row),
        "files": files,
        "checkpoint": checkpoint,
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


# ---------------------------------------------------------------------------
# Preview isolado (executa o site/jogo sem acesso à origem da plataforma)
# ---------------------------------------------------------------------------

_PREVIEW_HEADERS = {
    # sandbox sem allow-same-origin = origem opaca: o código gerado roda,
    # mas não lê cookies/localStorage nem chama a API como o usuário.
    "Content-Security-Policy": "sandbox allow-scripts allow-modals",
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


@router.post("/builder/projects/{project_id}/build-executable")
def build_executable(project_id: int, request: Request):
    _own_project(request, project_id)
    raise HTTPException(status_code=501, detail=EXECUTABLE_UNAVAILABLE_REASON)


@router.post("/images/generate")
def generate_image(payload: ImageIn, request: Request):
    current_user(request)
    raise HTTPException(status_code=503, detail=IMAGE_UNAVAILABLE_REASON)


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
        {"id": "site_builder", "name": "Criar site", "status": "available",
         "endpoint": "/api/v1/builder/generate", "method": "POST",
         "kind": "site",
         "description": "Site completo com preview e ZIP.",
         "reason": generation_note},
        {"id": "game_2d", "name": "Criar jogo 2D", "status": "available",
         "endpoint": "/api/v1/builder/generate", "method": "POST",
         "kind": "game",
         "description": "Jogo Canvas/JS jogável no preview.",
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
        {"id": "image", "name": "Gerar imagem", "status": "coming_soon",
         "endpoint": "/api/v1/images/generate", "method": "POST",
         "description": "Geração de imagem por IA.",
         "reason": IMAGE_UNAVAILABLE_REASON},
        {"id": "executable_build", "name": "Gerar executável",
         "status": "coming_soon",
         "endpoint": "/api/v1/builder/projects/{id}/build-executable",
         "method": "POST",
         "description": "Build .exe/APK/.app do projeto.",
         "reason": EXECUTABLE_UNAVAILABLE_REASON},
        {"id": "video", "name": "Criar vídeo", "status": "coming_soon",
         "endpoint": None, "method": None,
         "description": "Geração de vídeo por IA.",
         "reason": "Etapa futura do plano; sem provedor de vídeo "
                   "configurado/provado."},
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
            "plan_id": user["plan_id"],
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
