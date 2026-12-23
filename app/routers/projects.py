"""Projetos, arquivos (editor), upload e exportação ZIP."""
from __future__ import annotations

import io
import re
import zipfile
from pathlib import Path

from fastapi import APIRouter, File, HTTPException, Request, UploadFile
from fastapi.responses import Response
from pydantic import BaseModel, Field

from .. import db
from ..deps import current_user, get_settings, workspace_of
from ..security import now_iso
from ..services import jobs as jobs_service
from ..services.quotas import QuotaExceeded, check_project_quota, check_storage_quota

router = APIRouter(prefix="/api/v1/projects", tags=["projects"])
SAFE_PATH_RE = re.compile(r"^[A-Za-z0-9._\-/ ]+$")


class ProjectIn(BaseModel):
    name: str = Field(min_length=1, max_length=120)
    description: str = Field(default="", max_length=500)


class FileIn(BaseModel):
    path: str = Field(min_length=1, max_length=200)
    content: str = Field(default="", max_length=2_000_000)


def _own_project(request: Request, project_id: int):
    user = current_user(request)
    project = db.query_one(
        "SELECT * FROM projects WHERE id = ? AND owner_id = ?",
        (project_id, user["id"]),
    )
    if project is None:
        raise HTTPException(status_code=404, detail="Projeto não encontrado.")
    return user, project


def _validate_path(path: str) -> str:
    clean = path.strip().lstrip("/")
    if not clean or ".." in clean.split("/") or not SAFE_PATH_RE.match(clean):
        raise HTTPException(status_code=422, detail="Nome de arquivo inválido.")
    return clean


def _project_dict(project) -> dict:
    files = db.query_one(
        "SELECT COUNT(*) AS c, COALESCE(SUM(size_bytes),0) AS s"
        " FROM project_files WHERE project_id = ?",
        (project["id"],),
    )
    return {
        "id": project["id"],
        "name": project["name"],
        "description": project["description"],
        "created_at": project["created_at"],
        "updated_at": project["updated_at"],
        "file_count": files["c"],
        "size_bytes": files["s"],
    }


@router.get("")
def list_projects(request: Request):
    user = current_user(request)
    rows = db.query_all(
        "SELECT * FROM projects WHERE owner_id = ? ORDER BY updated_at DESC",
        (user["id"],),
    )
    return {"projects": [_project_dict(r) for r in rows]}


@router.post("", status_code=201)
def create_project(payload: ProjectIn, request: Request):
    user = current_user(request)
    try:
        check_project_quota(user)
    except QuotaExceeded as exc:
        raise HTTPException(status_code=429, detail=exc.message) from exc
    now = now_iso()
    project_id = db.execute(
        "INSERT INTO projects (workspace_id, owner_id, name, description, created_at, updated_at)"
        " VALUES (?, ?, ?, ?, ?, ?)",
        (workspace_of(user), user["id"], payload.name.strip(),
         payload.description.strip(), now, now),
    )
    project = db.query_one("SELECT * FROM projects WHERE id = ?", (project_id,))
    return {"project": _project_dict(project)}


@router.get("/{project_id}")
def get_project(project_id: int, request: Request):
    _, project = _own_project(request, project_id)
    files = db.query_all(
        "SELECT id, path, size_bytes, storage_path IS NOT NULL AS is_upload,"
        " created_at, updated_at FROM project_files WHERE project_id = ? ORDER BY path",
        (project_id,),
    )
    return {
        "project": _project_dict(project),
        "files": [dict(f) for f in files],
    }


@router.delete("/{project_id}")
def delete_project(project_id: int, request: Request):
    user, _ = _own_project(request, project_id)
    settings = get_settings(request)
    for f in db.query_all(
        "SELECT storage_path FROM project_files WHERE project_id = ?", (project_id,)
    ):
        if f["storage_path"]:
            target = settings.storage_dir / f["storage_path"]
            target.unlink(missing_ok=True)
    db.execute("DELETE FROM project_files WHERE project_id = ?", (project_id,))
    db.execute(
        "DELETE FROM projects WHERE id = ? AND owner_id = ?", (project_id, user["id"])
    )
    return {"ok": True}


@router.put("/{project_id}/files")
def save_file(project_id: int, payload: FileIn, request: Request):
    user, _ = _own_project(request, project_id)
    path = _validate_path(payload.path)
    size = len(payload.content.encode("utf-8"))
    existing = db.query_one(
        "SELECT * FROM project_files WHERE project_id = ? AND path = ?",
        (project_id, path),
    )
    try:
        check_storage_quota(user, size - (existing["size_bytes"] if existing else 0))
    except QuotaExceeded as exc:
        raise HTTPException(status_code=429, detail=exc.message) from exc
    now = now_iso()
    if existing:
        if existing["storage_path"]:
            (get_settings(request).storage_dir / existing["storage_path"]).unlink(
                missing_ok=True
            )
        db.execute(
            "UPDATE project_files SET content = ?, storage_path = NULL,"
            " size_bytes = ?, updated_at = ? WHERE id = ?",
            (payload.content, size, now, existing["id"]),
        )
        file_id = existing["id"]
    else:
        file_id = db.execute(
            "INSERT INTO project_files"
            " (project_id, path, content, storage_path, size_bytes, created_at, updated_at)"
            " VALUES (?, ?, ?, NULL, ?, ?, ?)",
            (project_id, path, payload.content, size, now, now),
        )
    db.execute("UPDATE projects SET updated_at = ? WHERE id = ?", (now, project_id))
    return {"file": {"id": file_id, "path": path, "size_bytes": size}}


@router.get("/{project_id}/files/{file_id}")
def get_file(project_id: int, file_id: int, request: Request):
    _own_project(request, project_id)
    f = db.query_one(
        "SELECT * FROM project_files WHERE id = ? AND project_id = ?",
        (file_id, project_id),
    )
    if f is None:
        raise HTTPException(status_code=404, detail="Arquivo não encontrado.")
    return {
        "file": {
            "id": f["id"],
            "path": f["path"],
            "size_bytes": f["size_bytes"],
            "is_upload": f["storage_path"] is not None,
            "content": f["content"],
            "updated_at": f["updated_at"],
        }
    }


@router.delete("/{project_id}/files/{file_id}")
def delete_file(project_id: int, file_id: int, request: Request):
    _own_project(request, project_id)
    f = db.query_one(
        "SELECT * FROM project_files WHERE id = ? AND project_id = ?",
        (file_id, project_id),
    )
    if f is None:
        raise HTTPException(status_code=404, detail="Arquivo não encontrado.")
    if f["storage_path"]:
        (get_settings(request).storage_dir / f["storage_path"]).unlink(missing_ok=True)
    db.execute("DELETE FROM project_files WHERE id = ?", (file_id,))
    return {"ok": True}


@router.post("/{project_id}/upload", status_code=201)
async def upload_file(project_id: int, request: Request, file: UploadFile = File(...)):
    user, _ = _own_project(request, project_id)
    settings = get_settings(request)
    name = _validate_path(Path(file.filename or "arquivo").name)
    data = await file.read(settings.max_upload_bytes + 1)
    if len(data) > settings.max_upload_bytes:
        raise HTTPException(
            status_code=413,
            detail=f"Arquivo acima do limite de {settings.max_upload_bytes // (1024*1024)} MB.",
        )
    if not data:
        raise HTTPException(status_code=422, detail="Arquivo vazio.")
    try:
        check_storage_quota(user, len(data))
    except QuotaExceeded as exc:
        raise HTTPException(status_code=429, detail=exc.message) from exc
    now = now_iso()
    file_id = db.execute(
        "INSERT INTO project_files"
        " (project_id, path, content, storage_path, size_bytes, created_at, updated_at)"
        " VALUES (?, ?, NULL, '', ?, ?, ?)",
        (project_id, name, len(data), now, now),
    ) if not db.query_one(
        "SELECT id FROM project_files WHERE project_id = ? AND path = ?",
        (project_id, name),
    ) else None
    if file_id is None:
        raise HTTPException(
            status_code=409, detail="Já existe arquivo com este nome no projeto."
        )
    relative = f"projects/{project_id}/{file_id}_{name}"
    target = settings.storage_dir / relative
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_bytes(data)
    db.execute(
        "UPDATE project_files SET storage_path = ? WHERE id = ?", (relative, file_id)
    )
    db.execute("UPDATE projects SET updated_at = ? WHERE id = ?", (now, project_id))
    return {"file": {"id": file_id, "path": name, "size_bytes": len(data)}}


@router.get("/{project_id}/download.zip")
def download_zip(project_id: int, request: Request):
    user, project = _own_project(request, project_id)
    settings = get_settings(request)
    job_id = jobs_service.create_job(
        user["id"], workspace_of(user), "project_export_zip",
        detail=f"Projeto {project['name']}",
    )
    buffer = io.BytesIO()
    try:
        with zipfile.ZipFile(buffer, "w", zipfile.ZIP_DEFLATED) as archive:
            for f in db.query_all(
                "SELECT * FROM project_files WHERE project_id = ? ORDER BY path",
                (project_id,),
            ):
                if f["storage_path"]:
                    archive.write(settings.storage_dir / f["storage_path"], f["path"])
                else:
                    archive.writestr(f["path"], f["content"] or "")
    except Exception as exc:  # registra a falha real no job
        jobs_service.finish_job(job_id, "failed", str(exc)[:300])
        raise HTTPException(status_code=500, detail="Falha ao gerar o ZIP.") from exc
    jobs_service.finish_job(job_id, "completed", f"Projeto {project['name']}")
    safe_name = re.sub(r"[^A-Za-z0-9._-]+", "-", project["name"]).strip("-") or "projeto"
    return Response(
        content=buffer.getvalue(),
        media_type="application/zip",
        headers={"Content-Disposition": f'attachment; filename="{safe_name}.zip"'},
    )
