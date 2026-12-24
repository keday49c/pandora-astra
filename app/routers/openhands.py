"""OpenHands (Frente C): painel de programação com sessões e chat
próprios, por cima do motor Builder existente — sem duplicar motor.

Fluxo: descrever no chat da sessão → job assíncrono com progresso
real (mesmos marcos do Builder) → arquivos reais → árvore/editor
(rotas de projects) → preview isolado → checkpoint automático +
edição por prompt → ZIP → executável pelo seletor existente
(routers/executable.py). Cota: a MESMA do Builder
(``builder_generation``, por usuário/plano, reservada ao enfileirar e
reembolsada uma vez em falha) — OpenHands não fura nem dobra a cota.
Fila: governor adaptativo CPU/RAM da VM, sem trava global.
"""
from __future__ import annotations

import asyncio
import json
import threading

from fastapi import APIRouter, HTTPException, Request
from fastapi.responses import StreamingResponse
from pydantic import BaseModel, Field

from .. import db
from ..deps import current_user, get_settings, workspace_of
from ..security import now_iso
from ..services import builder as builder_service
from ..services import executable as executable_service
from ..services import governor
from ..services import jobs as jobs_service
from ..services import openhands as openhands_service
from ..services.quotas import (
    QuotaExceeded,
    check_project_quota,
    check_storage_quota,
    daily_ai_limit,
    record_usage,
    reserve_daily_kind,
    used_today_kind, effective_plan_id)
from .projects import _checkpoint_dict, _create_checkpoint, _project_dict

router = APIRouter(prefix="/api/v1/openhands", tags=["openhands"])

GENERATE_KIND = "openhands_generate"
EDIT_KIND = "openhands_edit"
JOB_KINDS = (GENERATE_KIND, EDIT_KIND)


class SessionIn(BaseModel):
    title: str = Field(default="", max_length=120)
    kind: str = Field(default="code", max_length=20)
    project_id: int | None = None


class SessionPatch(BaseModel):
    title: str | None = Field(default=None, min_length=1, max_length=120)
    kind: str | None = Field(default=None, max_length=20)


class MessageIn(BaseModel):
    prompt: str = Field(min_length=3, max_length=4000)
    kind: str | None = Field(default=None, max_length=20)
    name: str = Field(default="", max_length=120)


class TerminalIn(BaseModel):
    command: str = Field(min_length=1, max_length=200)


def _quota_429(fn) -> None:
    try:
        fn()
    except QuotaExceeded as exc:
        raise HTTPException(status_code=429, detail=exc.message) from exc


def _valid_kind(kind: str) -> str:
    clean = (kind or "code").strip().lower()
    if clean not in openhands_service.KINDS:
        raise HTTPException(
            status_code=422,
            detail=f"kind inválido. Use: {', '.join(openhands_service.KINDS)}.")
    return clean


def _own_session(request: Request, session_id: int):
    user = current_user(request)
    row = db.query_one(
        "SELECT * FROM openhands_sessions WHERE id = ? AND owner_id = ?",
        (session_id, user["id"]))
    if row is None:
        raise HTTPException(status_code=404,
                            detail="Sessão OpenHands não encontrada.")
    return user, row


def _quota_block(settings, user) -> dict:
    limit = daily_ai_limit(settings, user)
    used = used_today_kind(user["id"], "builder_generation")
    return {
        "kind": "builder_generation",
        "used_today": used,
        "daily_limit": limit,
        "remaining_today": max(0, limit - used),
        "plan_id": effective_plan_id(user),
        "note": ("Mesma cota diária do Builder, por usuário/plano; "
                 "reserva ao enfileirar e reembolsa em falha."),
    }


def _job_response(row) -> dict:
    data = jobs_service.job_dict(row)
    payload = data.pop("payload", None) or {}
    data["session_id"] = payload.get("session_id")
    data["poll_url"] = f"/api/v1/openhands/jobs/{data['id']}"
    data["stream_url"] = f"/api/v1/openhands/jobs/{data['id']}/stream"
    return data


def _session_detail(settings, user, row) -> dict:
    session = openhands_service.session_dict(row)
    project_id = row["project_id"]
    messages = db.query_all(
        "SELECT id, role, content, job_id, created_at"
        " FROM openhands_messages WHERE session_id = ? ORDER BY id",
        (row["id"],))
    events = db.query_all(
        "SELECT id, job_id, level, message, created_at"
        " FROM openhands_events WHERE session_id = ?"
        " ORDER BY id DESC LIMIT 100", (row["id"],))
    job_rows = db.query_all(
        "SELECT DISTINCT j.* FROM jobs j"
        " JOIN openhands_messages m ON m.job_id = j.id"
        " WHERE m.session_id = ? ORDER BY j.id DESC LIMIT 20",
        (row["id"],))
    checkpoints = []
    if project_id:
        checkpoints = [_checkpoint_dict(r) for r in db.query_all(
            "SELECT * FROM project_checkpoints WHERE project_id = ?"
            " ORDER BY id DESC LIMIT 20", (project_id,))]
    return {
        "session": session,
        "messages": [dict(m) for m in messages],
        "events": [dict(e) for e in reversed(events)],
        "jobs": [_job_response(j) for j in job_rows],
        "files": openhands_service.file_tree(project_id),
        "checkpoints": checkpoints,
        "quota": _quota_block(settings, user),
        "executable_platforms": executable_service.toolchain_status(),
        "machine": openhands_service.machine_overview(settings),
        "ai_configured": settings.ai_configured,
    }


# ---------------------------------------------------------------------------
# Visão geral + sessões
# ---------------------------------------------------------------------------

@router.get("/overview")
def overview(request: Request):
    user = current_user(request)
    settings = get_settings(request)
    sessions = db.query_all(
        "SELECT * FROM openhands_sessions WHERE owner_id = ?"
        " ORDER BY updated_at DESC LIMIT 50", (user["id"],))
    return {
        "sessions": [openhands_service.session_dict(s) for s in sessions],
        "kinds": [{"id": k, "label": openhands_service.KIND_LABELS[k]}
                  for k in openhands_service.KINDS],
        "quota": _quota_block(settings, user),
        "executable_platforms": executable_service.toolchain_status(),
        "machine": openhands_service.machine_overview(settings),
        "ai_configured": settings.ai_configured,
        "terminal_commands": list(openhands_service.TERMINAL_COMMANDS),
    }


@router.post("/sessions", status_code=201)
def create_session(payload: SessionIn, request: Request):
    user = current_user(request)
    settings = get_settings(request)
    kind = _valid_kind(payload.kind)
    project_id = None
    title = payload.title.strip()
    if payload.project_id is not None:
        project = db.query_one(
            "SELECT * FROM projects WHERE id = ? AND owner_id = ?",
            (payload.project_id, user["id"]))
        if project is None:
            raise HTTPException(status_code=404,
                                detail="Projeto não encontrado.")
        project_id = project["id"]
        title = title or project["name"]
    now = now_iso()
    session_id = db.execute(
        "INSERT INTO openhands_sessions"
        " (workspace_id, owner_id, project_id, title, kind, status,"
        "  created_at, updated_at) VALUES (?, ?, ?, ?, ?, 'idle', ?, ?)",
        (workspace_of(user), user["id"], project_id,
         title or "Nova sessão OpenHands", kind, now, now))
    openhands_service.add_event(
        session_id,
        "Sessão OpenHands criada. Descreva o que quer construir; "
        "depois de gerar, peça alterações no mesmo chat.")
    row = db.query_one(
        "SELECT * FROM openhands_sessions WHERE id = ?", (session_id,))
    return _session_detail(settings, user, row)


@router.get("/sessions")
def list_sessions(request: Request):
    user = current_user(request)
    rows = db.query_all(
        "SELECT * FROM openhands_sessions WHERE owner_id = ?"
        " ORDER BY updated_at DESC LIMIT 50", (user["id"],))
    return {"sessions": [openhands_service.session_dict(r) for r in rows]}


@router.get("/sessions/{session_id}")
def get_session(session_id: int, request: Request):
    user, row = _own_session(request, session_id)
    return _session_detail(get_settings(request), user, row)


@router.patch("/sessions/{session_id}")
def patch_session(session_id: int, payload: SessionPatch, request: Request):
    user, row = _own_session(request, session_id)
    title = payload.title.strip() if payload.title else row["title"]
    kind = _valid_kind(payload.kind) if payload.kind else row["kind"]
    db.execute(
        "UPDATE openhands_sessions SET title = ?, kind = ?,"
        " updated_at = ? WHERE id = ?",
        (title, kind, now_iso(), session_id))
    updated = db.query_one(
        "SELECT * FROM openhands_sessions WHERE id = ?", (session_id,))
    return _session_detail(get_settings(request), user, updated)


@router.delete("/sessions/{session_id}")
def delete_session(session_id: int, request: Request):
    """Apaga a sessão/chat OpenHands; o projeto e os arquivos ficam."""
    user, _ = _own_session(request, session_id)
    db.execute("DELETE FROM openhands_events WHERE session_id = ?",
               (session_id,))
    db.execute("DELETE FROM openhands_messages WHERE session_id = ?",
               (session_id,))
    db.execute(
        "DELETE FROM openhands_sessions WHERE id = ? AND owner_id = ?",
        (session_id, user["id"]))
    return {"ok": True, "project_kept": True}


@router.post("/sessions/{session_id}/terminal")
def terminal(session_id: int, payload: TerminalIn, request: Request):
    """Terminal seguro somente leitura (sem shell no servidor)."""
    user, row = _own_session(request, session_id)
    settings = get_settings(request)
    result = openhands_service.run_terminal(
        row, payload.command, quota=_quota_block(settings, user))
    openhands_service.add_event(
        session_id, f"$ {result['command']}\n{result['output']}",
        level="info" if result["ok"] else "warn")
    return result


# ---------------------------------------------------------------------------
# Chat da sessão → job assíncrono (motor Builder, progresso real)
# ---------------------------------------------------------------------------

def _spawn(runner, settings, job_id: int, payload: dict) -> None:
    """Thread própria por job na fila adaptativa do governor (CPU/RAM
    da VM, teto próprio 6 igual ao Builder; timeout não trava)."""
    def _target():
        with governor.slot("documents", settings.data_dir, timeout=300,
                           caller="openhands_job", ceiling=6):
            asyncio.run(runner(settings, job_id, payload))
    threading.Thread(target=_target, daemon=True,
                     name=f"openhands-job-{job_id}").start()


def _refund(job_id: int, user_id: int, workspace_id, reason: str) -> None:
    record_usage(user_id, workspace_id, "builder_generation_refund", -1,
                 {"job_id": job_id, "via": "openhands",
                  "reason": reason[:200]})


def _stage(job_id: int, session_id: int, progress: int, stage: str,
           *, status: str | None = None) -> None:
    jobs_service.update_job(job_id, status=status, progress=progress,
                            stage=stage)
    openhands_service.add_event(session_id, stage, job_id=job_id)


def _finish_ok(job_id: int, payload: dict, outcome: dict,
               summary: str) -> None:
    session_id = payload["session_id"]
    project_id = outcome["project"]["id"]
    db.execute(
        "UPDATE openhands_sessions SET project_id = ?, status = 'idle',"
        " last_job_id = ?, updated_at = ? WHERE id = ?",
        (project_id, job_id, now_iso(), session_id))
    files = ", ".join(f["path"] for f in outcome["files"])
    source_note = (
        "gerado com a IA da Pandora Astra"
        if outcome["generation"]["source"] == "ai" else
        "gerado com modelo estruturado rotulado (IA indisponível "
        "nesta geração)")
    openhands_service.add_message(
        session_id, "assistant",
        f"{summary} ({source_note}).\nArquivos: {files}.\n"
        "Veja a árvore de arquivos e o preview ao lado, baixe o ZIP "
        "ou gere o executável (.exe/.apk). Para alterar, descreva a "
        "mudança aqui — crio um checkpoint antes de editar.",
        job_id=job_id)
    openhands_service.add_event(
        session_id, f"Concluído: {summary}.", job_id=job_id)
    jobs_service.finish_job(job_id, "completed", summary,
                            result=outcome, project_id=project_id)


def _finish_failed(job_id: int, payload: dict, exc: Exception) -> None:
    message = exc.message if isinstance(exc, QuotaExceeded) else str(exc)
    if jobs_service.finish_job(job_id, "failed", message[:300],
                               error=message[:500]):
        _refund(job_id, payload["user_id"], payload["workspace_id"],
                message)
        db.execute(
            "UPDATE openhands_sessions SET status = 'idle',"
            " updated_at = ? WHERE id = ?",
            (now_iso(), payload["session_id"]))
        openhands_service.add_message(
            payload["session_id"], "assistant",
            f"Não consegui concluir: {message[:300]}\n"
            "Sua cota foi reembolsada; tente de novo ou ajuste o pedido.",
            job_id=job_id)
        openhands_service.add_event(
            payload["session_id"], f"Falhou: {message[:300]}",
            level="error", job_id=job_id)


async def _run_generate(settings, job_id: int, payload: dict) -> None:
    session_id = payload["session_id"]
    kind = payload["kind"]
    try:
        _stage(job_id, session_id, 10, "Preparando a sessão OpenHands",
               status="running")
        user = db.query_one("SELECT * FROM users WHERE id = ?",
                            (payload["user_id"],))
        if user is None:
            raise RuntimeError("Usuário do job não existe mais.")
        _stage(job_id, session_id, 20,
               "Gerando com a Pandora Astra (GPT-6.3 Astra)"
               if settings.ai_configured else
               "Gerando com modelo estruturado (IA não configurada)")
        result = await builder_service.generate(
            settings, kind, payload["prompt"], payload.get("name", ""))
        _stage(job_id, session_id, 80, "Validando arquivos gerados")
        total = sum(len(f["content"].encode("utf-8"))
                    for f in result["files"])
        check_storage_quota(user, total)
        _stage(job_id, session_id, 90, "Gravando projeto e arquivos")
        now = now_iso()
        project_id = db.execute(
            "INSERT INTO projects"
            " (workspace_id, owner_id, name, description, kind,"
            "  generation_source, created_at, updated_at)"
            " VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
            (payload["workspace_id"], payload["user_id"], result["name"],
             payload["prompt"][:500], kind, result["source"], now, now))
        files = builder_service.write_project_files(
            settings, project_id, result["files"])
        record_usage(payload["user_id"], payload["workspace_id"],
                     "builder_generation_detail", 0,
                     {"kind": kind, "source": result["source"],
                      "project_id": project_id, "job_id": job_id,
                      "via": "openhands", "usage": result["usage"]})
        project_row = db.query_one(
            "SELECT * FROM projects WHERE id = ?", (project_id,))
        outcome = {
            "session_id": session_id,
            "project": _project_dict(project_row),
            "kind": kind,
            "files": files,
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
        _finish_ok(job_id, payload, outcome,
                   f"Projeto “{result['name']}” criado")
    except Exception as exc:  # falha vira mensagem + reembolso, nunca trava
        _finish_failed(job_id, payload, exc)


async def _run_edit(settings, job_id: int, payload: dict) -> None:
    session_id = payload["session_id"]
    project_id = payload["project_id"]
    try:
        _stage(job_id, session_id, 10,
               "Checkpoint e preparação da edição", status="running")
        project = db.query_one(
            "SELECT * FROM projects WHERE id = ? AND owner_id = ?",
            (project_id, payload["user_id"]))
        if project is None:
            raise RuntimeError("Projeto da sessão não encontrado.")
        current = builder_service.current_text_files(project_id)
        if not current:
            raise RuntimeError(
                "Projeto sem arquivos de texto para editar.")
        kind = (project["kind"]
                if project["kind"] in builder_service.KINDS else "code")
        _stage(job_id, session_id, 20,
               "Editando com a Pandora Astra (GPT-6.3 Astra)"
               if settings.ai_configured else
               "Editando com modelo estruturado (IA não configurada)")
        result = await builder_service.generate(
            settings, kind, payload["prompt"], project["name"],
            current_files=current)
        _stage(job_id, session_id, 80, "Validando arquivos gerados")
        _stage(job_id, session_id, 90, "Gravando arquivos editados")
        files = builder_service.write_project_files(
            settings, project_id, result["files"])
        db.execute(
            "UPDATE projects SET generation_source = ? WHERE id = ?",
            (result["source"], project_id))
        record_usage(payload["user_id"], payload["workspace_id"],
                     "builder_generation_detail", 0,
                     {"kind": kind, "source": result["source"],
                      "project_id": project_id, "edit": True,
                      "job_id": job_id, "via": "openhands",
                      "usage": result["usage"]})
        project_row = db.query_one(
            "SELECT * FROM projects WHERE id = ?", (project_id,))
        outcome = {
            "session_id": session_id,
            "project": _project_dict(project_row),
            "files": files,
            "checkpoint": payload.get("checkpoint"),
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
        _finish_ok(job_id, payload, outcome,
                   f"Projeto “{project['name']}” atualizado")
    except Exception as exc:
        _finish_failed(job_id, payload, exc)


def resume_pending_jobs(settings) -> dict:
    """Restart: retoma 'queued', encerra 'running' órfão com reembolso
    e destrava a sessão (status volta a idle)."""
    resumed = refunded = 0
    for row in db.query_all(
            "SELECT * FROM jobs WHERE kind IN (?, ?)"
            " AND status = 'running'", JOB_KINDS):
        payload = jobs_service.job_dict(row).get("payload") or {}
        if jobs_service.finish_job(
                row["id"], "failed", "interrompido por restart",
                error="A geração foi interrompida por reinício do "
                      "servidor. Sua cota foi reembolsada; tente de novo."):
            _refund(row["id"], row["user_id"], row["workspace_id"],
                    "restart")
            if payload.get("session_id"):
                db.execute(
                    "UPDATE openhands_sessions SET status = 'idle',"
                    " updated_at = ? WHERE id = ?",
                    (now_iso(), payload["session_id"]))
                openhands_service.add_event(
                    payload["session_id"],
                    "Job interrompido por reinício do servidor; "
                    "cota reembolsada.", level="error",
                    job_id=row["id"])
            refunded += 1
    for row in db.query_all(
            "SELECT * FROM jobs WHERE kind IN (?, ?)"
            " AND status = 'queued' ORDER BY id", JOB_KINDS):
        payload = jobs_service.job_dict(row).get("payload")
        if not payload:
            if jobs_service.finish_job(row["id"], "failed", "sem payload",
                                       error="Job sem dados para retomar."):
                _refund(row["id"], row["user_id"], row["workspace_id"],
                        "sem payload")
                refunded += 1
            continue
        runner = _run_generate if row["kind"] == GENERATE_KIND else _run_edit
        _spawn(runner, settings, row["id"], payload)
        resumed += 1
    return {"resumed": resumed, "refunded": refunded}


@router.post("/sessions/{session_id}/messages", status_code=202)
def send_message(session_id: int, payload: MessageIn, request: Request):
    """Descrever (1ª vez) ou pedir alteração (checkpoint antes).

    Responde 202 com o job; acompanhe em GET /openhands/jobs/{id}
    ou .../stream (SSE). Uma geração por sessão de cada vez (409 se
    já houver uma rodando nesta sessão — não é trava global).
    """
    user, session = _own_session(request, session_id)
    settings = get_settings(request)
    prompt = payload.prompt.strip()
    project_id = session["project_id"]
    if session["last_job_id"]:
        last = db.query_one(
            "SELECT status FROM jobs WHERE id = ?",
            (session["last_job_id"],))
        if last is not None and last["status"] in ("queued", "running"):
            raise HTTPException(
                status_code=409,
                detail="Esta sessão já tem uma geração em andamento. "
                       "Acompanhe o progresso e envie a próxima "
                       "mensagem quando concluir.")
    checkpoint = None
    if project_id:
        if not builder_service.current_text_files(project_id):
            raise HTTPException(
                status_code=422,
                detail="Projeto da sessão sem arquivos de texto para "
                       "editar. Crie uma nova sessão para gerar outro.")
        kind = session["kind"]
        job_kind = EDIT_KIND
    else:
        kind = _valid_kind(payload.kind or session["kind"])
        _quota_429(lambda: check_project_quota(user))
        job_kind = GENERATE_KIND
    _quota_429(lambda: reserve_daily_kind(
        settings, user, workspace_of(user), "builder_generation",
        "gerações do Builder/OpenHands",
        {"kind": kind, "via": "openhands", "session_id": session_id,
         "reserved": True}))
    try:
        if project_id:
            checkpoint = _create_checkpoint(
                settings, user, project_id,
                f"OpenHands antes da edição: {prompt[:60]}",
                "Checkpoint automático antes de editar por prompt "
                "na sessão OpenHands.")
    except HTTPException:
        _refund(0, user["id"], workspace_of(user),
                "checkpoint falhou antes do job")
        raise
    job_payload = {
        "user_id": user["id"], "workspace_id": workspace_of(user),
        "session_id": session_id, "kind": kind, "prompt": prompt,
        "name": payload.name.strip(), "project_id": project_id,
        "checkpoint": checkpoint,
    }
    job_id = jobs_service.create_job(
        user["id"], workspace_of(user), job_kind, status="queued",
        detail=f"OpenHands sessão {session_id}: {prompt[:80]}",
        payload=job_payload, project_id=project_id)
    openhands_service.add_message(session_id, "user", prompt,
                                  job_id=job_id)
    openhands_service.add_event(
        session_id,
        ("Edição enfileirada (checkpoint criado antes)."
         if project_id else "Geração enfileirada."),
        job_id=job_id)
    db.execute(
        "UPDATE openhands_sessions SET status = 'running', kind = ?,"
        " last_job_id = ?, updated_at = ? WHERE id = ?",
        (kind, job_id, now_iso(), session_id))
    _spawn(_run_edit if project_id else _run_generate,
           settings, job_id, job_payload)
    row = db.query_one("SELECT * FROM jobs WHERE id = ?", (job_id,))
    return _job_response(row)


def _own_job(request: Request, job_id: int):
    user = current_user(request)
    row = db.query_one(
        "SELECT * FROM jobs WHERE id = ? AND user_id = ?"
        " AND kind IN (?, ?)", (job_id, user["id"], *JOB_KINDS))
    if row is None:
        raise HTTPException(status_code=404, detail="Job não encontrado.")
    return row


@router.get("/jobs/{job_id}")
def get_job(job_id: int, request: Request):
    return _job_response(_own_job(request, job_id))


@router.get("/jobs/{job_id}/stream")
async def stream_job(job_id: int, request: Request):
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
