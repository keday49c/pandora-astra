"""Produtividade/exportação (v0.8) + biblioteca de prompts.

Exporta documento avulso, artefato ou projeto para DOCX/XLSX/PPTX/PDF/CSV
(geradores stdlib em services/office.py), importa CSV e devolve resumo
estatístico calculado (sem IA) e expõe o CRUD da biblioteca de prompts
(services/prompt_library.py). Tudo autenticado e isolado por usuário;
exportação não consome cota de IA (só registra no ledger p/ métrica).
"""
from __future__ import annotations

import re
import unicodedata

from fastapi import APIRouter, File, HTTPException, Request, UploadFile
from fastapi.responses import Response
from pydantic import BaseModel, Field

from .. import db
from ..deps import current_user, get_settings, workspace_of
from ..services import governor
from ..services import office as office_service
from ..services import prompt_library
from ..services.office import OfficeError
from ..services.quotas import QuotaExceeded, reserve_daily_kind

router = APIRouter(prefix="/api/v1/office", tags=["office"])

# Teto do documento montado a partir de um projeto (arquivos de texto).
PROJECT_EXPORT_MAX_CHARS = 1_500_000


class ExportIn(BaseModel):
    title: str = Field(default="Documento", max_length=200)
    content: str = Field(min_length=1, max_length=2_000_000)
    format: str = Field(max_length=10)
    sheet_name: str = Field(default="Dados", max_length=31)


class CsvSummaryIn(BaseModel):
    content: str = Field(min_length=1, max_length=2_000_000)
    has_header: bool = True
    delimiter: str | None = Field(default=None, max_length=1)


class PromptIn(BaseModel):
    title: str = Field(min_length=1, max_length=160)
    content: str = Field(min_length=1, max_length=20_000)
    category: str | None = Field(default=None, max_length=60)
    tags: list[str] = Field(default_factory=list, max_length=10)
    favorite: bool = False


class PromptUpdate(BaseModel):
    title: str | None = Field(default=None, min_length=1, max_length=160)
    content: str | None = Field(default=None, min_length=1,
                                 max_length=20_000)
    category: str | None = Field(default=None, max_length=60)
    tags: list[str] | None = Field(default=None, max_length=10)
    favorite: bool | None = None


def _safe_filename(title: str, extension: str) -> str:
    ascii_title = unicodedata.normalize("NFKD", title or "documento")
    ascii_title = ascii_title.encode("ascii", "ignore").decode("ascii")
    base = re.sub(r"[^A-Za-z0-9._-]+", "-", ascii_title).strip("-._")
    return f"{base or 'documento'}.{extension}"


def _download(request: Request, user, title: str, content: str, fmt: str,
              sheet_name: str = "Dados", source: str = "document") -> Response:
    try:
        with governor.slot("documents", get_settings(request).data_dir,
                           timeout=15, caller="office_export", ceiling=4):
            data, media_type, extension = office_service.export_document(
                title, content, fmt, sheet_name)
    except OfficeError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    try:
        reserve_daily_kind(get_settings(request), user, workspace_of(user),
                           "office_export", "exportações Office",
                           {"format": extension, "source": source,
                            "bytes": len(data)}, multiplier=10)
    except QuotaExceeded as exc:
        raise HTTPException(status_code=429, detail=exc.message) from exc
    return Response(
        content=data, media_type=media_type,
        headers={"Content-Disposition":
                 f'attachment; filename="{_safe_filename(title, extension)}"'})


# --------------------------------------------------------------------------
# Exportação
# --------------------------------------------------------------------------
@router.post("/export")
def export_document(payload: ExportIn, request: Request):
    """Documento avulso (markdown/texto/CSV) -> arquivo para baixar.

    format: docx | xlsx (tabela markdown/CSV; texto vira coluna única) |
    pptx (#/## abre slide, --- separa) | pdf (texto paginado) | csv.
    """
    user = current_user(request)
    return _download(request, user, payload.title, payload.content, payload.format,
                     payload.sheet_name)


@router.get("/artifacts/{artifact_id}/export")
def export_artifact(artifact_id: int, request: Request,
                    format: str = "docx"):
    user = current_user(request)
    artifact = db.query_one(
        "SELECT * FROM artifacts WHERE id = ? AND owner_id = ?",
        (artifact_id, user["id"]))
    if artifact is None:
        raise HTTPException(status_code=404,
                            detail="Artefato não encontrado.")
    content = artifact["content"] or ""
    if not content.strip():
        raise HTTPException(
            status_code=422,
            detail="Artefato sem conteúdo de texto para exportar.")
    return _download(request, user, artifact["name"], content, format,
                     source="artifact")


@router.get("/projects/{project_id}/export")
def export_project(project_id: int, request: Request,
                   format: str = "docx"):
    """Projeto -> documento com descrição e arquivos de texto.

    xlsx/csv viram a tabela de arquivos (caminho, tamanho, atualizado em);
    docx/pptx/pdf trazem o conteúdo. Arquivo binário (sem texto no banco)
    é listado como omitido, nunca inventado.
    """
    user = current_user(request)
    project = db.query_one(
        "SELECT * FROM projects WHERE id = ? AND owner_id = ?",
        (project_id, user["id"]))
    if project is None:
        raise HTTPException(status_code=404,
                            detail="Projeto não encontrado.")
    files = db.query_all(
        "SELECT path, content, size_bytes, updated_at FROM project_files"
        " WHERE project_id = ? ORDER BY path", (project_id,))
    fmt = format.strip().lower().lstrip(".")
    if fmt in ("xlsx", "csv"):
        rows = [["arquivo", "tamanho_bytes", "atualizado_em"]]
        rows += [[f["path"], str(f["size_bytes"]), f["updated_at"]]
                 for f in files]
        if len(rows) == 1:
            rows.append(["(sem arquivos)", "0", ""])
        content = "\n".join(
            "| " + " | ".join(cell.replace("|", "/") for cell in row) + " |"
            for row in [rows[0], ["---"] * 3] + rows[1:])
        return _download(request, user, project["name"], content, fmt,
                         sheet_name="Arquivos", source="project")
    parts = [f"# {project['name']}"]
    if project["description"]:
        parts.append(project["description"])
    parts.append(f"Arquivos: {len(files)}")
    total = sum(len(p) for p in parts)
    truncated = False
    for file_row in files:
        text = file_row["content"]
        header = f"## {file_row['path']}"
        if text is None:
            parts.append(header)
            parts.append("(arquivo binário ou enviado por upload: "
                         "conteúdo não incluído nesta exportação)")
            continue
        chunk = f"{header}\n\n```\n{text}\n```"
        if total + len(chunk) > PROJECT_EXPORT_MAX_CHARS:
            truncated = True
            parts.append(header)
            parts.append("(omitido: limite de tamanho da exportação)")
            continue
        parts.append(chunk)
        total += len(chunk)
    if truncated:
        parts.append("Aviso: exportação truncada no limite de "
                     f"{PROJECT_EXPORT_MAX_CHARS} caracteres; arquivos "
                     "restantes foram listados sem conteúdo.")
    return _download(request, user, project["name"], "\n\n".join(parts), fmt,
                     source="project")


# --------------------------------------------------------------------------
# Importação de CSV + resumo estatístico (sem IA)
# --------------------------------------------------------------------------
@router.post("/csv/summary")
def csv_summary(payload: CsvSummaryIn, request: Request):
    current_user(request)
    try:
        with governor.slot("indexing", get_settings(request).data_dir,
                           timeout=15, caller="office_csv_summary",
                           ceiling=4):
            summary = office_service.summarize_csv(
                payload.content, has_header=payload.has_header,
                delimiter=payload.delimiter)
    except OfficeError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    return {"summary": summary}


@router.post("/csv/summary/upload")
async def csv_summary_upload(request: Request,
                             file: UploadFile = File(...),
                             has_header: bool = True):
    current_user(request)
    settings = get_settings(request)
    raw = await file.read()
    if len(raw) > settings.max_upload_bytes:
        raise HTTPException(
            status_code=413,
            detail="Arquivo acima do limite de upload do servidor "
                   f"({settings.max_upload_bytes} bytes).")
    if not raw.strip():
        raise HTTPException(status_code=422, detail="Arquivo vazio.")
    try:
        text = raw.decode("utf-8-sig")
    except UnicodeDecodeError:
        # CSV de Excel pt-BR antigo costuma vir em cp1252.
        text = raw.decode("cp1252", errors="replace")
    try:
        summary = office_service.summarize_csv(text, has_header=has_header)
    except OfficeError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    return {"filename": file.filename, "summary": summary}


# --------------------------------------------------------------------------
# Biblioteca de prompts
# --------------------------------------------------------------------------
def _prompt_or_404(fn, *args, **kwargs):
    try:
        return fn(*args, **kwargs)
    except prompt_library.PromptNotFound as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except prompt_library.PromptQuotaExceeded as exc:
        raise HTTPException(status_code=429, detail=exc.message) from exc
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc


@router.get("/prompts")
def list_prompts(request: Request, category: str | None = None,
                 favorite: bool | None = None, q: str | None = None):
    user = current_user(request)
    prompts = prompt_library.list_prompts(
        user["id"], category=category, favorite=favorite, q=q)
    return {"prompts": prompts}


@router.post("/prompts", status_code=201)
def create_prompt(payload: PromptIn, request: Request):
    user = current_user(request)
    prompt = _prompt_or_404(
        prompt_library.create_prompt, user, workspace_of(user),
        title=payload.title, content=payload.content,
        category=payload.category, tags=payload.tags,
        favorite=payload.favorite)
    return {"prompt": prompt}


@router.get("/prompts/categories")
def prompt_categories(request: Request):
    user = current_user(request)
    return {"categories": prompt_library.categories(user["id"])}


@router.get("/prompts/usage")
def prompt_usage(request: Request):
    user = current_user(request)
    return {"usage": prompt_library.usage(user)}


@router.get("/prompts/{prompt_id}")
def get_prompt(prompt_id: int, request: Request):
    user = current_user(request)
    return {"prompt": _prompt_or_404(prompt_library.get_prompt,
                                     user["id"], prompt_id)}


@router.patch("/prompts/{prompt_id}")
def update_prompt(prompt_id: int, payload: PromptUpdate, request: Request):
    user = current_user(request)
    prompt = _prompt_or_404(
        prompt_library.update_prompt, user, prompt_id,
        title=payload.title, content=payload.content,
        category=payload.category, tags=payload.tags,
        favorite=payload.favorite)
    return {"prompt": prompt}


@router.delete("/prompts/{prompt_id}")
def delete_prompt(prompt_id: int, request: Request):
    user = current_user(request)
    _prompt_or_404(prompt_library.delete_prompt, user["id"], prompt_id)
    return {"ok": True}


@router.post("/prompts/{prompt_id}/favorite")
def toggle_prompt_favorite(prompt_id: int, request: Request):
    user = current_user(request)
    prompt = _prompt_or_404(prompt_library.toggle_favorite,
                            user["id"], prompt_id)
    return {"prompt": prompt}


@router.post("/prompts/{prompt_id}/use")
def use_prompt(prompt_id: int, request: Request):
    """Registra o uso e devolve o prompt (frontend insere no chat)."""
    user = current_user(request)
    prompt = _prompt_or_404(prompt_library.record_use,
                            user["id"], prompt_id)
    return {"prompt": prompt}
