"""Sandbox interno: execução isolada de código Python gerado.

- Só usuário logado (visitante não executa código: superfície de abuso
  anônima mesmo com isolamento; visitante lê link com teto próprio).
- Código direto (bloco do chat) ou arquivo .py de projeto do próprio
  usuário. Limites/cota/rate por plano, backend-enforced, ledger
  kind=sandbox_run (reembolso só se nem chegou a executar).
- Erro do código do usuário é 200 com status=error/timeout/... e a
  saída capturada; erro HTTP é só para cota/validação/indisponível.
"""
from __future__ import annotations

import asyncio
from pathlib import Path

from fastapi import APIRouter, HTTPException, Request
from pydantic import BaseModel, Field

from .. import db
from ..deps import current_user, get_settings, workspace_of
from ..services import sandbox as sandbox_service
from ..services.quotas import (QuotaExceeded, check_rate_limit,
                               record_usage, reserve_daily_kind,
                               used_today_kind, effective_plan_id)

router = APIRouter(prefix="/api/v1/sandbox", tags=["sandbox"])


class RunIn(BaseModel):
    code: str | None = Field(default=None, max_length=300_000)
    language: str = Field(default="python", max_length=30)
    stdin: str = Field(default="", max_length=sandbox_service.MAX_STDIN_BYTES)
    project_id: int | None = None
    path: str | None = Field(default=None, max_length=500)


def _ensure_enabled(request: Request) -> None:
    if not getattr(get_settings(request), "sandbox_enabled", True):
        raise HTTPException(
            status_code=503,
            detail="Execução isolada desativada neste servidor.")


@router.get("/status")
def sandbox_status(request: Request):
    user = current_user(request)
    _ensure_enabled(request)
    status = sandbox_service.status_for_plan(effective_plan_id(user))
    status["quota"] = {
        "used_today": used_today_kind(user["id"], "sandbox_run"),
        "daily_limit": status["limits"]["daily"],
    }
    status["plan_id"] = effective_plan_id(user)
    return status


def _code_from_project(user, project_id: int, path: str) -> str:
    project = db.query_one(
        "SELECT id FROM projects WHERE id = ? AND owner_id = ?",
        (project_id, user["id"]))
    if project is None:
        raise HTTPException(status_code=404, detail="Projeto não encontrado.")
    if Path(path).suffix.lower() != ".py":
        raise HTTPException(
            status_code=422,
            detail=("Só arquivos .py são executados no sandbox nesta "
                    "versão (HTML roda no preview do projeto)."))
    row = db.query_one(
        "SELECT content FROM project_files WHERE project_id = ? AND path = ?",
        (project_id, path))
    if row is None or row["content"] is None:
        raise HTTPException(
            status_code=404, detail="Arquivo não encontrado no projeto.")
    return row["content"]


@router.post("/run")
async def sandbox_run(payload: RunIn, request: Request):
    user = current_user(request)
    _ensure_enabled(request)
    settings = get_settings(request)
    language = sandbox_service.normalize_language(payload.language)
    if language is None:
        raise HTTPException(
            status_code=422,
            detail=("Linguagem não executada no sandbox nesta versão: "
                    f"{payload.language}. Disponível: Python. "
                    "HTML roda no preview do projeto."))
    if payload.project_id is not None:
        if not payload.path:
            raise HTTPException(
                status_code=422,
                detail="Informe o caminho do arquivo do projeto.")
        code = _code_from_project(user, payload.project_id, payload.path)
        source = {"project_id": payload.project_id, "path": payload.path}
    else:
        code = payload.code or ""
        source = {"origin": "chat_code_block"}
    if not code.strip():
        raise HTTPException(status_code=422, detail="Código vazio.")
    limits = sandbox_service.sandbox_limits_for_plan(effective_plan_id(user))
    if len(code.encode("utf-8")) > limits["max_code_bytes"]:
        raise HTTPException(
            status_code=413,
            detail=(f"Código acima do limite de "
                    f"{limits['max_code_bytes'] // 1024} KB do seu plano."))
    workspace_id = workspace_of(user)
    try:
        check_rate_limit(f"sandbox_run:user:{user['id']}",
                         sandbox_service.SANDBOX_RATE_PER_MINUTE,
                         label="execuções")
        reserve_daily_kind(settings, user, workspace_id, "sandbox_run",
                           "execuções no sandbox", source,
                           limit=limits["daily"])
    except QuotaExceeded as exc:
        raise HTTPException(status_code=429, detail=exc.message) from exc
    try:
        result = await asyncio.to_thread(
            sandbox_service.run_python, code,
            stdin_text=payload.stdin, limits=limits,
            storage_dir=settings.storage_dir, user_id=user["id"])
    except (sandbox_service.SandboxBusy,
            sandbox_service.SandboxUnavailable) as exc:
        # Nem executou: devolve a cota reservada.
        record_usage(user["id"], workspace_id, "sandbox_run_refund", -1,
                     source)
        status_code = 429 if isinstance(
            exc, sandbox_service.SandboxBusy) else 503
        raise HTTPException(status_code=status_code,
                            detail=exc.message) from exc
    result["language"] = language
    result["source"] = source
    result["quota"] = {
        "used_today": used_today_kind(user["id"], "sandbox_run"),
        "daily_limit": limits["daily"],
    }
    return result
