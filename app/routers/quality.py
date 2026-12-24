"""Quality Engine, Performance Lab e Observability (seções 70, 72, 74).

Rotas:

- ``GET  /api/v1/quality/checks`` — catálogo e pontuação documentada.
- ``POST /api/v1/quality/projects/{id}/evaluate`` — avalia projeto real
  do usuário (OWNER avalia qualquer projeto).
- ``POST /api/v1/quality/evaluate`` — avalia arquivos em memória
  (prévia antes de salvar, ex.: saída do Builder).
- ``POST /api/v1/quality/performance/run`` — OWNER: mede health, lista
  de projetos e capabilities no próprio processo (ASGI, sem rede),
  compara com o baseline salvo e, se pedido, salva novo baseline no
  ``data_dir``.
- ``GET  /api/v1/quality/performance/baseline`` — OWNER: baseline salvo
  (``data_dir/performance_baseline.json`` ou ``PERFORMANCE_BASELINE.md``
  da raiz do repo).
- ``GET  /api/v1/quality/observability`` e alias
  ``GET  /api/v1/admin/observability`` — OWNER: contadores, latências e
  erros recentes sanitizados (memória do processo).
- ``POST .../observability/reset`` — OWNER: zera as métricas em memória.

Nenhuma rota devolve segredo, cookie ou conteúdo de arquivo do projeto;
logs/métricas passam pela sanitização de ``services/observability``.
"""
from __future__ import annotations

import logging
import time
from pathlib import Path

import httpx
from fastapi import APIRouter, HTTPException, Request
from pydantic import BaseModel, Field

from .. import db
from ..deps import current_user, get_settings, request_id
from ..security import SESSION_COOKIE
from ..services import governor, observability
from ..services import quality as quality_service

router = APIRouter(prefix="/api/v1/quality", tags=["quality"])
observability_router = APIRouter(prefix="/api/v1/admin", tags=["admin"])

_REPO_ROOT = Path(__file__).resolve().parents[2]
_MAX_INLINE_TOTAL_CHARS = 5_000_000


def _owner(request: Request):
    user = current_user(request)
    if user["role"] != "OWNER":
        raise HTTPException(status_code=403, detail="Somente o proprietário.")
    return user


class EvaluateProjectIn(BaseModel):
    require_entry: bool = True


class InlineFileIn(BaseModel):
    path: str = Field(min_length=1, max_length=300)
    content: str = Field(default="", max_length=1_000_000)


class EvaluateInlineIn(BaseModel):
    files: list[InlineFileIn] = Field(min_length=0, max_length=200)
    require_entry: bool = True


class PerformanceRunIn(BaseModel):
    iterations: int = Field(default=30, ge=1, le=100)
    warmup: int = Field(default=5, ge=0, le=20)
    compare: bool = True
    save_baseline: bool = False


# ---------------------------------------------------------------------------
# Quality Engine
# ---------------------------------------------------------------------------

@router.get("/checks")
def checks_catalog(request: Request):
    current_user(request)
    return quality_service.quality_checks_catalog()


def _record_evaluation(request: Request, report: dict, source: str) -> None:
    observability.metrics.incr(
        "quality_evaluations_total", source=source,
        overall_status=report["overall_status"])
    observability.metrics.observe(
        "quality_evaluation_duration_ms", report["duration_ms"],
        source=source)
    observability.log_event(
        "quality_evaluated", request_id=request_id(request),
        logger=observability.get_logger("quality"), source=source,
        project_id=report.get("project_id"), score=report["score"],
        overall_status=report["overall_status"])


@router.post("/projects/{project_id}/evaluate")
def evaluate_project(project_id: int, payload: EvaluateProjectIn,
                     request: Request):
    user = current_user(request)
    if user["role"] == "OWNER":
        project = db.query_one("SELECT * FROM projects WHERE id = ?",
                               (project_id,))
    else:
        project = db.query_one(
            "SELECT * FROM projects WHERE id = ? AND owner_id = ?",
            (project_id, user["id"]))
    if project is None:
        raise HTTPException(status_code=404, detail="Projeto não encontrado.")
    settings = get_settings(request)
    with governor.slot("indexing", settings.data_dir, timeout=30,
                       caller="quality_evaluate", ceiling=2):
        report = quality_service.evaluate_project_from_db(
            project_id, storage_dir=settings.storage_dir,
            require_entry=payload.require_entry)
    _record_evaluation(request, report, source="project")
    return {"project": {"id": project["id"], "name": project["name"]},
            "report": report}


@router.post("/evaluate")
def evaluate_inline(payload: EvaluateInlineIn, request: Request):
    current_user(request)
    total_chars = sum(len(f.content) for f in payload.files)
    if total_chars > _MAX_INLINE_TOTAL_CHARS:
        raise HTTPException(
            status_code=413,
            detail="Arquivos grandes demais para avaliação em memória; "
                   "salve o projeto e avalie pelo id.")
    with governor.slot("indexing", get_settings(request).data_dir,
                       timeout=30, caller="quality_evaluate_inline",
                       ceiling=2):
        report = quality_service.evaluate_project(
            [{"path": f.path, "content": f.content} for f in payload.files],
            require_entry=payload.require_entry)
    _record_evaluation(request, report, source="inline")
    return {"report": report}


# ---------------------------------------------------------------------------
# Performance Lab (OWNER)
# ---------------------------------------------------------------------------

def _baseline_candidates(request: Request) -> list[tuple[str, Path]]:
    settings = get_settings(request)
    return [
        ("data_dir/performance_baseline.json",
         settings.data_dir / "performance_baseline.json"),
        ("PERFORMANCE_BASELINE.md", _REPO_ROOT / "PERFORMANCE_BASELINE.md"),
    ]


def _load_saved_baseline(request: Request) -> tuple[str, dict] | None:
    for label, path in _baseline_candidates(request):
        if path.is_file():
            try:
                return label, quality_service.load_baseline(path)
            except (ValueError, OSError):
                continue
    return None


@router.get("/performance/baseline")
def performance_baseline(request: Request):
    _owner(request)
    found = _load_saved_baseline(request)
    if found is None:
        raise HTTPException(
            status_code=404,
            detail="Nenhum baseline de performance salvo ainda.")
    label, baseline = found
    return {"source": label, "baseline": baseline}


@router.post("/performance/run")
async def performance_run(payload: PerformanceRunIn, request: Request):
    """Mede os endpoints no próprio processo via transporte ASGI.

    Reaproveita somente o cookie de sessão do OWNER chamador (para
    projetos/capabilities responderem 200); nada sai para a rede. As
    chamadas internas também passam pelo middleware de observabilidade
    quando ele está instalado.
    """
    _owner(request)
    settings = get_settings(request)
    cookies = {}
    session = request.cookies.get(SESSION_COOKIE)
    if session:
        cookies[SESSION_COOKIE] = session
    started = time.perf_counter()
    transport = httpx.ASGITransport(app=request.app)
    async with httpx.AsyncClient(
            transport=transport, base_url="http://pandora-astra.local",
            cookies=cookies,
            headers={"X-Requested-With": "PandoraAstra"}) as client:
        report = await quality_service.measure_endpoints_async(
            client, iterations=payload.iterations, warmup=payload.warmup)

    comparison = None
    baseline_source = None
    if payload.compare:
        found = _load_saved_baseline(request)
        if found is not None:
            baseline_source, baseline = found
            comparison = quality_service.compare_to_baseline(report, baseline)

    saved_to = None
    if payload.save_baseline:
        target = settings.data_dir / "performance_baseline.json"
        quality_service.save_baseline(report, target)
        saved_to = "data_dir/performance_baseline.json"

    observability.metrics.incr(
        "performance_runs_total",
        overall_status=(comparison or {}).get("overall_status", "NOT_RUN"))
    observability.log_event(
        "performance_measured", request_id=request_id(request),
        logger=observability.get_logger("quality"),
        iterations=payload.iterations,
        duration_ms=round((time.perf_counter() - started) * 1000, 3),
        comparison_status=(comparison or {}).get("overall_status"),
        saved_baseline=bool(saved_to))
    return {"report": report, "comparison": comparison,
            "baseline_source": baseline_source, "saved_to": saved_to}


# ---------------------------------------------------------------------------
# Observability (OWNER)
# ---------------------------------------------------------------------------

@router.get("/observability")
@observability_router.get("/observability")
def observability_snapshot(request: Request, error_limit: int = 20):
    _owner(request)
    limit = min(max(error_limit, 0), 100)
    return {"observability": observability.observability_snapshot(limit)}


@router.post("/projects/{project_id}/improvement-plan")
def improvement_plan_project(project_id: int, payload: EvaluateProjectIn,
                             request: Request):
    """Melhoria automática (seção 73): plano priorizado do projeto."""
    data = evaluate_project(project_id, payload, request)
    return {"project": data["project"],
            "report": data["report"],
            "improvement_plan": quality_service.improvement_plan(
                data["report"])}


@router.post("/improvement-plan")
def improvement_plan_inline(payload: EvaluateInlineIn, request: Request):
    data = evaluate_inline(payload, request)
    return {"report": data["report"],
            "improvement_plan": quality_service.improvement_plan(
                data["report"])}


@router.get("/observability/alerts")
@observability_router.get("/observability/alerts")
def observability_alerts(request: Request):
    _owner(request)
    return {"alerts": observability.evaluate_alerts()}


@router.post("/observability/reset")
@observability_router.post("/observability/reset")
def observability_reset(request: Request):
    _owner(request)
    observability.reset_metrics()
    observability.log_event(
        "observability_reset", level=logging.WARNING,
        request_id=request_id(request),
        logger=observability.get_logger("observability"))
    return {"ok": True,
            "observability": observability.observability_snapshot()}
