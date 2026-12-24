"""Pesquisa (seção 21): documental no conteúdo do usuário + web honesta.

Cota: cada busca/comparação/relatório conta 1 no ledger diário do plano
(kind ``research``, mesmo teto diário do plano, backend-enforced).
Relatório salvo como artefato também respeita a cota de armazenamento.
"""
from __future__ import annotations

from fastapi import APIRouter, HTTPException, Request
from pydantic import BaseModel, Field

from .. import db
from ..deps import current_user, get_settings, workspace_of
from ..security import now_iso
from ..services import governor
from ..services import research as research_service
from ..services.quotas import (QuotaExceeded, check_storage_quota,
                               record_usage, reserve_daily_kind,
                               used_today_kind, daily_ai_limit)

router = APIRouter(prefix="/api/v1/research", tags=["research"])


class SearchIn(BaseModel):
    query: str = Field(min_length=2, max_length=300)
    sources: list[str] | None = None
    limit: int = Field(default=20, ge=1, le=50)


class CompareIn(BaseModel):
    a_type: str = Field(max_length=30)
    a_id: int
    b_type: str = Field(max_length=30)
    b_id: int


class ReportIn(BaseModel):
    query: str = Field(min_length=2, max_length=300)
    sources: list[str] | None = None
    title: str | None = Field(default=None, max_length=200)
    save_as_artifact: bool = True


def _charge(request: Request, user, action: str) -> None:
    settings = get_settings(request)
    try:
        reserve_daily_kind(settings, user, workspace_of(user), "research",
                           "pesquisas", {"action": action})
    except QuotaExceeded as exc:
        raise HTTPException(status_code=429, detail=exc.message) from exc


def _sources(raw: list[str] | None) -> tuple[str, ...]:
    if not raw:
        return research_service.SOURCES
    chosen = tuple(s for s in raw if s in research_service.SOURCES)
    if not chosen:
        raise HTTPException(
            status_code=422,
            detail="sources inválido. Use projects, artifacts e/ou memories.")
    return chosen


@router.get("/status")
def research_status(request: Request):
    user = current_user(request)
    settings = get_settings(request)
    return {
        "documental": {
            "available": True,
            "sources": list(research_service.SOURCES),
            "description": "Busca nos seus projetos, arquivos, artefatos "
                           "e memórias, com trechos e fonte citada.",
        },
        "web": research_service.web_status(),
        "quota": {
            "used_today": used_today_kind(user["id"], "research"),
            "daily_limit": daily_ai_limit(settings, user),
        },
    }


@router.post("/search")
def search(payload: SearchIn, request: Request):
    user = current_user(request)
    sources = _sources(payload.sources)
    _charge(request, user, "search")
    try:
        with governor.slot("indexing", get_settings(request).data_dir,
                           timeout=15, caller="research_search",
                           ceiling=4):
            return research_service.search(
                user["id"], payload.query, sources, payload.limit)
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc


@router.post("/compare")
def compare(payload: CompareIn, request: Request):
    user = current_user(request)
    _charge(request, user, "compare")
    result = research_service.compare(
        user["id"], payload.a_type, payload.a_id,
        payload.b_type, payload.b_id)
    if result is None:
        raise HTTPException(
            status_code=404,
            detail="Documento não encontrado (ou não pertence a você).")
    return result


@router.post("/report", status_code=201)
def report(payload: ReportIn, request: Request):
    user = current_user(request)
    sources = _sources(payload.sources)
    _charge(request, user, "report")
    try:
        with governor.slot("indexing", get_settings(request).data_dir,
                           timeout=30, caller="research_report",
                           ceiling=4):
            title, markdown, found = research_service.build_report(
                user["id"], payload.query, sources, payload.title)
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    artifact = None
    if payload.save_as_artifact:
        try:
            check_storage_quota(user, len(markdown.encode("utf-8")))
        except QuotaExceeded as exc:
            raise HTTPException(status_code=429, detail=exc.message) from exc
        now = now_iso()
        artifact_id = db.execute(
            "INSERT INTO artifacts"
            " (workspace_id, owner_id, project_id, conversation_id, type,"
            "  name, content, storage_path, version, created_at, updated_at)"
            " VALUES (?, ?, NULL, NULL, 'document', ?, ?, NULL, 1, ?, ?)",
            (workspace_of(user), user["id"], title, markdown, now, now))
        artifact = {"id": artifact_id, "name": title, "type": "document"}
    return {
        "title": title, "markdown": markdown, "artifact": artifact,
        "total_matches": found["total_matches"],
        "documents_scanned": found["documents_scanned"],
    }


@router.post("/web-search")
async def web_search(payload: SearchIn, request: Request):
    user = current_user(request)
    status = research_service.web_status()
    if not status["configured"]:
        # Honesto: sem provedor não há pesquisa web — e não cobra cota.
        raise HTTPException(status_code=503, detail=status["message"])
    _charge(request, user, "web_search")
    try:
        results = await research_service.web_search(
            payload.query, payload.limit)
    except Exception as exc:  # provedor fora do ar / chave inválida
        raise HTTPException(
            status_code=502,
            detail="O provedor de pesquisa web não respondeu. "
                   "Tente de novo em instantes.") from exc
    return {"query": payload.query, "mode": "web",
            "provider": status["provider"], "results": results}
