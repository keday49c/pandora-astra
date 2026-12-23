"""Projetos, arquivos (editor), upload e exportação ZIP."""
from __future__ import annotations

import io
import json
import re
import shutil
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


class CheckpointIn(BaseModel):
    name: str = Field(default="", max_length=160)
    message: str = Field(default="", max_length=500)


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


def _snapshot_file_version(settings, project_id: int, existing) -> None:
    """Guarda a versão anterior do arquivo (texto no banco; upload copiado)."""
    now = now_iso()
    version_id = db.execute(
        "INSERT INTO file_versions"
        " (project_id, file_id, path, content, storage_path, size_bytes, created_at)"
        " VALUES (?, ?, ?, ?, NULL, ?, ?)",
        (project_id, existing["id"], existing["path"], existing["content"],
         existing["size_bytes"], now),
    )
    if existing["storage_path"]:
        source = settings.storage_dir / existing["storage_path"]
        if source.is_file():
            relative = (
                f"file_versions/{project_id}/{version_id}_{Path(existing['path']).name}"
            )
            target = settings.storage_dir / relative
            target.parent.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(source, target)
            db.execute(
                "UPDATE file_versions SET storage_path = ? WHERE id = ?",
                (relative, version_id),
            )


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
        "kind": project["kind"] if "kind" in project.keys() else "project",
        "generation_source": (
            project["generation_source"]
            if "generation_source" in project.keys() else None
        ),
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
    for table in ("project_files", "file_versions", "project_checkpoints"):
        for f in db.query_all(
            f"SELECT storage_path FROM {table} WHERE project_id = ?", (project_id,)
        ):
            if f["storage_path"]:
                (settings.storage_dir / f["storage_path"]).unlink(missing_ok=True)
    db.execute("DELETE FROM file_versions WHERE project_id = ?", (project_id,))
    db.execute("DELETE FROM project_checkpoints WHERE project_id = ?", (project_id,))
    db.execute(
        "UPDATE artifacts SET project_id = NULL WHERE project_id = ?", (project_id,)
    )
    db.execute(
        "UPDATE conversations SET project_id = NULL WHERE project_id = ?",
        (project_id,),
    )
    db.execute(
        "UPDATE automations SET project_id = NULL WHERE project_id = ?",
        (project_id,),
    )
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
        _snapshot_file_version(get_settings(request), project_id, existing)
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
    settings = get_settings(request)
    if f["storage_path"]:
        (settings.storage_dir / f["storage_path"]).unlink(missing_ok=True)
    for v in db.query_all(
        "SELECT storage_path FROM file_versions WHERE project_id = ? AND file_id = ?",
        (project_id, file_id),
    ):
        if v["storage_path"]:
            (settings.storage_dir / v["storage_path"]).unlink(missing_ok=True)
    db.execute(
        "DELETE FROM file_versions WHERE project_id = ? AND file_id = ?",
        (project_id, file_id),
    )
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


# ---------------------------------------------------------------------------
# Histórico de arquivo (v0.3)
# ---------------------------------------------------------------------------

def _own_file(project_id: int, file_id: int):
    f = db.query_one(
        "SELECT * FROM project_files WHERE id = ? AND project_id = ?",
        (file_id, project_id),
    )
    if f is None:
        raise HTTPException(status_code=404, detail="Arquivo não encontrado.")
    return f


@router.get("/{project_id}/files/{file_id}/versions")
@router.get("/{project_id}/files/{file_id}/history")
def list_file_versions(project_id: int, file_id: int, request: Request):
    _own_project(request, project_id)
    _own_file(project_id, file_id)
    rows = db.query_all(
        "SELECT id, file_id, path, content, storage_path IS NOT NULL AS is_upload,"
        " size_bytes, created_at FROM file_versions"
        " WHERE project_id = ? AND file_id = ? ORDER BY id DESC",
        (project_id, file_id),
    )
    return {"versions": [dict(r) for r in rows]}


@router.post("/{project_id}/files/{file_id}/versions/{version_id}/restore")
def restore_file_version(project_id: int, file_id: int, version_id: int,
                         request: Request):
    _own_project(request, project_id)
    settings = get_settings(request)
    current = _own_file(project_id, file_id)
    version = db.query_one(
        "SELECT * FROM file_versions WHERE id = ? AND project_id = ? AND file_id = ?",
        (version_id, project_id, file_id),
    )
    if version is None:
        raise HTTPException(status_code=404, detail="Versão não encontrada.")
    # A versão atual também entra no histórico antes de restaurar.
    _snapshot_file_version(settings, project_id, current)
    now = now_iso()
    if version["storage_path"]:
        source = settings.storage_dir / version["storage_path"]
        if not source.is_file():
            raise HTTPException(
                status_code=410, detail="Arquivo desta versão não está mais no storage."
            )
        relative = f"projects/{project_id}/{file_id}_{Path(current['path']).name}"
        target = settings.storage_dir / relative
        target.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(source, target)
        if current["storage_path"] and current["storage_path"] != relative:
            (settings.storage_dir / current["storage_path"]).unlink(missing_ok=True)
        db.execute(
            "UPDATE project_files SET content = NULL, storage_path = ?,"
            " size_bytes = ?, updated_at = ? WHERE id = ?",
            (relative, version["size_bytes"], now, file_id),
        )
    else:
        if current["storage_path"]:
            (settings.storage_dir / current["storage_path"]).unlink(missing_ok=True)
        db.execute(
            "UPDATE project_files SET content = ?, storage_path = NULL,"
            " size_bytes = ?, updated_at = ? WHERE id = ?",
            (version["content"] or "", version["size_bytes"], now, file_id),
        )
    db.execute("UPDATE projects SET updated_at = ? WHERE id = ?", (now, project_id))
    restored = _own_file(project_id, file_id)
    return {"file": {"id": restored["id"], "path": restored["path"],
                     "size_bytes": restored["size_bytes"],
                     "content": restored["content"],
                     "is_upload": restored["storage_path"] is not None}}


# ---------------------------------------------------------------------------
# Checkpoints de projeto (v0.3): snapshot ZIP dos arquivos no storage
# ---------------------------------------------------------------------------

def _create_checkpoint(settings, user, project_id: int, name: str,
                       message: str) -> dict:
    files = db.query_all(
        "SELECT * FROM project_files WHERE project_id = ? ORDER BY path",
        (project_id,),
    )
    manifest = []
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w", zipfile.ZIP_DEFLATED) as archive:
        for f in files:
            if f["storage_path"]:
                source = settings.storage_dir / f["storage_path"]
                data = source.read_bytes() if source.is_file() else b""
                archive.writestr(f["path"], data)
                manifest.append({"path": f["path"], "size_bytes": len(data),
                                 "is_upload": True})
            else:
                data = (f["content"] or "").encode("utf-8")
                archive.writestr(f["path"], data)
                manifest.append({"path": f["path"], "size_bytes": len(data),
                                 "is_upload": False})
    zip_bytes = buffer.getvalue()
    try:
        check_storage_quota(user, len(zip_bytes))
    except QuotaExceeded as exc:
        raise HTTPException(status_code=429, detail=exc.message) from exc
    now = now_iso()
    checkpoint_id = db.execute(
        "INSERT INTO project_checkpoints"
        " (project_id, owner_id, name, message, storage_path, file_count,"
        "  total_bytes, size_bytes, manifest, created_at)"
        " VALUES (?, ?, ?, ?, '', ?, ?, ?, ?, ?)",
        (project_id, user["id"], name, message, len(manifest),
         sum(m["size_bytes"] for m in manifest), len(zip_bytes),
         json.dumps(manifest, ensure_ascii=False), now),
    )
    relative = f"checkpoints/{project_id}/{checkpoint_id}.zip"
    target = settings.storage_dir / relative
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_bytes(zip_bytes)
    db.execute(
        "UPDATE project_checkpoints SET storage_path = ? WHERE id = ?",
        (relative, checkpoint_id),
    )
    row = db.query_one(
        "SELECT * FROM project_checkpoints WHERE id = ?", (checkpoint_id,)
    )
    return _checkpoint_dict(row)


def _checkpoint_dict(row, *, with_files: bool = False) -> dict:
    data = {
        "id": row["id"],
        "project_id": row["project_id"],
        "name": row["name"],
        "message": row["message"],
        "file_count": row["file_count"],
        "total_bytes": row["total_bytes"],
        "size_bytes": row["size_bytes"],
        "created_at": row["created_at"],
    }
    if with_files:
        try:
            data["files"] = json.loads(row["manifest"] or "[]")
        except ValueError:
            data["files"] = []
    return data


def _own_checkpoint(project_id: int, checkpoint_id: int):
    row = db.query_one(
        "SELECT * FROM project_checkpoints WHERE id = ? AND project_id = ?",
        (checkpoint_id, project_id),
    )
    if row is None:
        raise HTTPException(status_code=404, detail="Checkpoint não encontrado.")
    return row


@router.post("/{project_id}/checkpoints", status_code=201)
def create_checkpoint(project_id: int, payload: CheckpointIn, request: Request):
    user, _ = _own_project(request, project_id)
    name = payload.name.strip() or f"Checkpoint de {now_iso()[:16].replace('T', ' ')}"
    checkpoint = _create_checkpoint(
        get_settings(request), user, project_id, name, payload.message.strip()
    )
    return {"checkpoint": checkpoint}


@router.get("/{project_id}/checkpoints")
def list_checkpoints(project_id: int, request: Request):
    _own_project(request, project_id)
    rows = db.query_all(
        "SELECT * FROM project_checkpoints WHERE project_id = ? ORDER BY id DESC",
        (project_id,),
    )
    return {"checkpoints": [_checkpoint_dict(r) for r in rows]}


@router.get("/{project_id}/checkpoints/{checkpoint_id}")
def get_checkpoint(project_id: int, checkpoint_id: int, request: Request):
    _own_project(request, project_id)
    row = _own_checkpoint(project_id, checkpoint_id)
    return {"checkpoint": _checkpoint_dict(row, with_files=True)}


@router.delete("/{project_id}/checkpoints/{checkpoint_id}")
def delete_checkpoint(project_id: int, checkpoint_id: int, request: Request):
    _own_project(request, project_id)
    row = _own_checkpoint(project_id, checkpoint_id)
    (get_settings(request).storage_dir / row["storage_path"]).unlink(missing_ok=True)
    db.execute("DELETE FROM project_checkpoints WHERE id = ?", (checkpoint_id,))
    return {"ok": True}


@router.post("/{project_id}/checkpoints/{checkpoint_id}/restore")
def restore_checkpoint(project_id: int, checkpoint_id: int, request: Request):
    user, _ = _own_project(request, project_id)
    settings = get_settings(request)
    row = _own_checkpoint(project_id, checkpoint_id)
    archive_path = settings.storage_dir / row["storage_path"]
    if not archive_path.is_file():
        raise HTTPException(
            status_code=410, detail="Arquivo do checkpoint não está mais no storage."
        )
    try:
        manifest = {m["path"]: m for m in json.loads(row["manifest"] or "[]")}
    except ValueError:
        manifest = {}
    # Checkpoint automático do estado atual antes de restaurar.
    pre_restore = _create_checkpoint(
        settings, user, project_id,
        f"Pré-restauração do checkpoint {checkpoint_id}",
        "Criado automaticamente antes da restauração.",
    )
    now = now_iso()
    with zipfile.ZipFile(archive_path) as archive:
        entries = [(info.filename, archive.read(info.filename))
                   for info in archive.infolist() if not info.is_dir()]
    for f in db.query_all(
        "SELECT storage_path FROM project_files WHERE project_id = ?", (project_id,)
    ):
        if f["storage_path"]:
            (settings.storage_dir / f["storage_path"]).unlink(missing_ok=True)
    db.execute("DELETE FROM project_files WHERE project_id = ?", (project_id,))
    restored = []
    for path, data in entries:
        clean = _validate_path(path)
        is_upload = bool(manifest.get(path, {}).get("is_upload"))
        if is_upload:
            file_id = db.execute(
                "INSERT INTO project_files"
                " (project_id, path, content, storage_path, size_bytes,"
                "  created_at, updated_at) VALUES (?, ?, NULL, '', ?, ?, ?)",
                (project_id, clean, len(data), now, now),
            )
            relative = f"projects/{project_id}/{file_id}_{Path(clean).name}"
            target = settings.storage_dir / relative
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_bytes(data)
            db.execute(
                "UPDATE project_files SET storage_path = ? WHERE id = ?",
                (relative, file_id),
            )
        else:
            file_id = db.execute(
                "INSERT INTO project_files"
                " (project_id, path, content, storage_path, size_bytes,"
                "  created_at, updated_at) VALUES (?, ?, ?, NULL, ?, ?, ?)",
                (project_id, clean, data.decode("utf-8", "replace"),
                 len(data), now, now),
            )
        # Mantém o histórico associado ao arquivo restaurado (mesmo caminho).
        db.execute(
            "UPDATE file_versions SET file_id = ? WHERE project_id = ? AND path = ?",
            (file_id, project_id, clean),
        )
        restored.append({"id": file_id, "path": clean, "size_bytes": len(data)})
    db.execute("UPDATE projects SET updated_at = ? WHERE id = ?", (now, project_id))
    return {
        "ok": True,
        "restored_checkpoint_id": checkpoint_id,
        "pre_restore_checkpoint": pre_restore,
        "files": restored,
    }
