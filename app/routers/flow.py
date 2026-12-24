"""Rotas de Agentes/Flow (v0.9): CRUD de fluxos + execução assíncrona.

Integração (app/main.py, outra frente): importar ``flow`` de
``.routers`` e ``app.include_router(flow.router)``; no lifespan,
``flow.resume_pending_flow_jobs(settings)`` e, para o agendamento
daily/weekly disparar sozinho, chamar ``flow.run_due_flows(settings)``
no mesmo laço do agendador de automações (ou cron externo batendo em
``POST /api/v1/flows/run-due`` autenticado).

Definição persistida como artefato ``type='flow'`` (JSON em content);
execução = job ``kind='flow_run'`` com etapas no resultado.
Cota: ``flow_run`` diária do plano, reservada ao enfileirar e
reembolsada em falha (nós de IA/automação têm cota própria).
"""
from __future__ import annotations

import asyncio
import json
import threading
from datetime import datetime, timezone

from fastapi import APIRouter, HTTPException, Request
from pydantic import BaseModel, Field

from .. import db
from ..deps import current_user, get_settings, workspace_of
from ..security import now_iso
from ..services import flow as flow_service
from ..services import jobs as jobs_service
from ..services.quotas import QuotaExceeded, record_usage, reserve_daily_kind

router = APIRouter(prefix="/api/v1/flows", tags=["flows"])

_semaphore = threading.BoundedSemaphore(4)


class FlowIn(BaseModel):
    name: str = Field(min_length=1, max_length=160)
    definition: dict


class FlowPatch(BaseModel):
    name: str | None = Field(default=None, min_length=1, max_length=160)
    definition: dict | None = None


class FlowRunIn(BaseModel):
    input: str = Field(default="", max_length=8000)


def _spawn(settings, job_id: int, payload: dict) -> None:
    def _target():
        with _semaphore:
            asyncio.run(flow_service.execute_flow(settings, job_id, payload))
    threading.Thread(target=_target, daemon=True,
                     name=f"flow-run-{job_id}").start()


def _validated(definition: dict) -> dict:
    try:
        clean = flow_service.validate_definition(definition)
    except flow_service.FlowError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    if clean["schedule"] != "manual" and not clean["next_run_at"]:
        clean["next_run_at"] = flow_service.next_run_at(clean["schedule"])
    if clean["schedule"] == "manual":
        clean["next_run_at"] = None
    return clean


def _own_flow(request: Request, flow_id: int):
    user = current_user(request)
    row = db.query_one(
        "SELECT * FROM artifacts WHERE id = ? AND owner_id = ?"
        " AND type = 'flow'", (flow_id, user["id"]))
    if row is None:
        raise HTTPException(status_code=404, detail="Fluxo não encontrado.")
    return user, row


def _flow_dict(row) -> dict:
    try:
        definition = json.loads(row["content"] or "{}")
    except ValueError:
        definition = {"nodes": [], "schedule": "manual"}
    return {"id": row["id"], "name": row["name"],
            "definition": definition,
            "created_at": row["created_at"],
            "updated_at": row["updated_at"]}


@router.post("", status_code=201)
def create_flow(payload: FlowIn, request: Request):
    user = current_user(request)
    workspace_id = workspace_of(user)
    definition = _validated(payload.definition)
    now = now_iso()
    flow_id = db.execute(
        "INSERT INTO artifacts"
        " (workspace_id, owner_id, project_id, conversation_id, type, name,"
        "  content, storage_path, version, created_at, updated_at)"
        " VALUES (?, ?, NULL, NULL, 'flow', ?, ?, NULL, 1, ?, ?)",
        (workspace_id, user["id"], payload.name,
         json.dumps(definition, ensure_ascii=False), now, now))
    row = db.query_one("SELECT * FROM artifacts WHERE id = ?", (flow_id,))
    return _flow_dict(row)


@router.get("")
def list_flows(request: Request):
    user = current_user(request)
    rows = db.query_all(
        "SELECT * FROM artifacts WHERE owner_id = ? AND type = 'flow'"
        " ORDER BY id DESC LIMIT 100", (user["id"],))
    return {"flows": [_flow_dict(row) for row in rows]}


@router.get("/node-types")
def node_types(request: Request):
    """Catálogo de nós para o editor do frontend (sem promessa falsa)."""
    current_user(request)
    settings = get_settings(request)
    return {"node_types": [
        {"type": "ai_prompt", "name": "Prompt de IA",
         "fields": ["prompt", "mode"],
         "available": settings.ai_configured,
         "reason": None if settings.ai_configured
         else "IA não configurada neste servidor."},
        {"type": "document", "name": "Documento",
         "fields": ["title", "template"], "available": True,
         "reason": None},
        {"type": "automation", "name": "Automação existente",
         "fields": ["automation_id"], "available": True, "reason": None},
        {"type": "condition_contains", "name": "Condição (texto contém)",
         "fields": ["text", "contains", "case_sensitive", "on_false"],
         "available": True, "reason": None},
        {"type": "wait", "name": "Espera",
         "fields": ["seconds"], "available": True, "reason": None},
    ], "templates": ["{{input}}", "{{previous}}", "{{steps.N}}"],
        "schedules": list(flow_service.SCHEDULES),
        "editor": {
            "node_fields": ["id", "name", "x", "y"],
            "edges": "definition.edges = [{from, to}] por id do nó; "
                     "as conexões definem a ordem de execução "
                     "(ordenação topológica, ciclo rejeitado).",
            "execution": "sequencial, sem ramificação verdadeiro/falso "
                         "nem paralelismo; condição para o fluxo ou "
                         "pula o próximo nó (on_false).",
            "max_nodes": flow_service.MAX_NODES,
        }}


@router.get("/runs/{job_id}")
def get_flow_run(job_id: int, request: Request):
    user = current_user(request)
    row = db.query_one(
        "SELECT * FROM jobs WHERE id = ? AND user_id = ?"
        " AND kind = 'flow_run'", (job_id, user["id"]))
    if row is None:
        raise HTTPException(status_code=404,
                            detail="Execução não encontrada.")
    return _job_response(row)


@router.get("/{flow_id}")
def get_flow(flow_id: int, request: Request):
    _, row = _own_flow(request, flow_id)
    return _flow_dict(row)


@router.put("/{flow_id}")
def update_flow(flow_id: int, payload: FlowPatch, request: Request):
    _, row = _own_flow(request, flow_id)
    name = payload.name or row["name"]
    definition = _validated(payload.definition) \
        if payload.definition is not None \
        else json.loads(row["content"] or "{}")
    db.execute(
        "UPDATE artifacts SET name = ?, content = ?,"
        " version = version + 1, updated_at = ? WHERE id = ?",
        (name, json.dumps(definition, ensure_ascii=False),
         now_iso(), flow_id))
    return _flow_dict(db.query_one(
        "SELECT * FROM artifacts WHERE id = ?", (flow_id,)))


@router.delete("/{flow_id}")
def delete_flow(flow_id: int, request: Request):
    _own_flow(request, flow_id)
    db.execute("DELETE FROM artifacts WHERE id = ?", (flow_id,))
    return {"deleted": True, "id": flow_id}


def _enqueue_run(settings, user, flow_row, input_text: str,
                 trigger: str) -> int:
    workspace_id = workspace_of(user)
    try:
        definition = flow_service.validate_definition(
            json.loads(flow_row["content"] or "{}"))
    except (flow_service.FlowError, ValueError) as exc:
        raise HTTPException(
            status_code=422,
            detail=f"Definição do fluxo inválida: {exc}") from exc
    try:
        reserve_daily_kind(settings, user, workspace_id, "flow_run",
                           "fluxos", {"flow_id": flow_row["id"],
                                      "trigger": trigger})
    except QuotaExceeded as exc:
        raise HTTPException(status_code=429, detail=exc.message) from exc
    payload = {"user_id": user["id"], "workspace_id": workspace_id,
               "flow_id": flow_row["id"], "flow_name": flow_row["name"],
               "definition": definition, "input": input_text,
               "trigger": trigger}
    job_id = jobs_service.create_job(
        user["id"], workspace_id, "flow_run", status="queued",
        detail=f"Fluxo: {flow_row['name']}", payload=payload)
    _spawn(settings, job_id, payload)
    return job_id


def _job_response(row) -> dict:
    data = jobs_service.job_dict(row)
    payload = data.pop("payload", None) or {}
    data["flow_id"] = payload.get("flow_id") or \
        (data.get("result") or {}).get("flow_id")
    data["poll_url"] = f"/api/v1/flows/runs/{data['id']}"
    return data


@router.post("/{flow_id}/run", status_code=202)
def run_flow(flow_id: int, payload: FlowRunIn, request: Request):
    user, row = _own_flow(request, flow_id)
    job_id = _enqueue_run(get_settings(request), user, row,
                          payload.input, "manual")
    return _job_response(db.query_one(
        "SELECT * FROM jobs WHERE id = ?", (job_id,)))


@router.get("/{flow_id}/runs")
def list_flow_runs(flow_id: int, request: Request):
    user, _ = _own_flow(request, flow_id)
    rows = db.query_all(
        "SELECT * FROM jobs WHERE user_id = ? AND kind = 'flow_run'"
        " ORDER BY id DESC LIMIT 50", (user["id"],))
    runs = []
    for row in rows:
        data = _job_response(row)
        if data.get("flow_id") == flow_id:
            runs.append(data)
    return {"runs": runs}


def run_due_flows(settings, owner_id: int | None = None) -> list[dict]:
    """Enfileira fluxos agendados vencidos (agendador ou run-due)."""
    now = datetime.now(timezone.utc).isoformat(timespec="seconds")
    sql = ("SELECT * FROM artifacts WHERE type = 'flow'")
    params: list = []
    if owner_id is not None:
        sql += " AND owner_id = ?"
        params.append(owner_id)
    results = []
    for row in db.query_all(sql, tuple(params)):
        try:
            definition = json.loads(row["content"] or "{}")
        except ValueError:
            continue
        if definition.get("schedule") in (None, "manual"):
            continue
        next_run = definition.get("next_run_at")
        if not next_run or next_run > now:
            continue
        user = db.query_one("SELECT * FROM users WHERE id = ?",
                            (row["owner_id"],))
        if user is None:
            continue
        definition["last_run_at"] = now
        definition["next_run_at"] = flow_service.next_run_at(
            definition["schedule"])
        db.execute(
            "UPDATE artifacts SET content = ?, updated_at = ? WHERE id = ?",
            (json.dumps(definition, ensure_ascii=False), now_iso(),
             row["id"]))
        refreshed = db.query_one(
            "SELECT * FROM artifacts WHERE id = ?", (row["id"],))
        try:
            job_id = _enqueue_run(settings, user, refreshed, "",
                                  "scheduled")
            results.append({"flow_id": row["id"], "status": "queued",
                            "job_id": job_id})
        except HTTPException as exc:  # cota: registra e segue
            results.append({"flow_id": row["id"], "status": "failed",
                            "error": str(exc.detail)[:200]})
    return results


@router.post("/run-due")
def run_due(request: Request):
    user = current_user(request)
    return {"results": run_due_flows(get_settings(request),
                                     owner_id=user["id"])}


def resume_pending_flow_jobs(settings) -> dict:
    """Retoma fluxos enfileirados; órfãos 'running' falham com reembolso.

    Um nó ``wait`` longo interrompido por restart NÃO continua de onde
    parou: o job falha honestamente e a cota volta.
    """
    resumed = refunded = 0
    for row in db.query_all(
            "SELECT * FROM jobs WHERE kind = 'flow_run'"
            " AND status IN ('queued', 'running') ORDER BY id"):
        payload = json.loads(row["payload"]) if row["payload"] else None
        if row["status"] == "queued" and payload:
            _spawn(settings, row["id"], payload)
            resumed += 1
        elif jobs_service.finish_job(
                row["id"], "failed",
                "Interrompido por reinício do servidor; cota reembolsada.",
                error="restart"):
            record_usage(row["user_id"], row["workspace_id"],
                         "flow_run_refund", -1,
                         {"job_id": row["id"], "reason": "restart"})
            refunded += 1
    return {"resumed": resumed, "refunded": refunded}
