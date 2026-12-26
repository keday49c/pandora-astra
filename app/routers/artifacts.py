"""Artefatos (v0.3): documentos/código gerados ou salvos pelo usuário.

CRUD autenticado e isolado por usuário; PUT incrementa a versão e guarda
snapshot da versão anterior em artifact_versions.
"""
from __future__ import annotations

import html as html_lib
import re

from fastapi import APIRouter, HTTPException, Request
from fastapi.responses import FileResponse, Response
from pydantic import BaseModel, Field

from .. import db
from ..deps import current_user, get_settings, workspace_of
from ..services.media import resolve_storage_path
from ..security import now_iso
from ..services.quotas import QuotaExceeded, check_storage_quota

router = APIRouter(prefix="/api/v1/artifacts", tags=["artifacts"])

# Extensão sugerida no download quando o nome não tem uma.
_TYPE_EXTENSIONS = {
    "document": "md", "markdown": "md", "text": "txt", "code": "txt",
    "html": "html", "data": "json", "image": "png", "audio": "wav",
    "video": "mp4", "music": "wav",
}


class ArtifactIn(BaseModel):
    name: str = Field(min_length=1, max_length=200)
    type: str = Field(default="document", max_length=40)
    content: str = Field(default="", max_length=2_000_000)
    project_id: int | None = None
    conversation_id: int | None = None


class ArtifactUpdate(BaseModel):
    name: str | None = Field(default=None, min_length=1, max_length=200)
    type: str | None = Field(default=None, max_length=40)
    content: str | None = Field(default=None, max_length=2_000_000)
    project_id: int | None = None
    conversation_id: int | None = None


def _own_artifact(request: Request, artifact_id: int):
    user = current_user(request)
    artifact = db.query_one(
        "SELECT * FROM artifacts WHERE id = ? AND owner_id = ?",
        (artifact_id, user["id"]),
    )
    if artifact is None:
        raise HTTPException(status_code=404, detail="Artefato não encontrado.")
    return user, artifact


def _validate_links(user, project_id, conversation_id) -> None:
    if project_id is not None and db.query_one(
        "SELECT id FROM projects WHERE id = ? AND owner_id = ?",
        (project_id, user["id"]),
    ) is None:
        raise HTTPException(status_code=404, detail="Projeto não encontrado.")
    if conversation_id is not None and db.query_one(
        "SELECT id FROM conversations WHERE id = ? AND owner_id = ?",
        (conversation_id, user["id"]),
    ) is None:
        raise HTTPException(status_code=404, detail="Conversa não encontrada.")


def _artifact_dict(artifact, *, with_content: bool = True) -> dict:
    content = artifact["content"] or ""
    data = {
        "id": artifact["id"],
        "project_id": artifact["project_id"],
        "conversation_id": artifact["conversation_id"],
        "type": artifact["type"],
        "name": artifact["name"],
        "version": artifact["version"],
        "size_bytes": max(int(artifact["size_bytes"] or 0),
                          len(content.encode("utf-8"))),
        "download_url": (f"/api/v1/artifacts/{artifact['id']}/download"
                         if artifact["storage_path"] else None),
        "media_url": (f"/api/v1/media/download/{artifact['id']}?inline=1"
                      if artifact["storage_path"] else None),
        "created_at": artifact["created_at"],
        "updated_at": artifact["updated_at"],
    }
    if with_content:
        data["content"] = content
    else:
        data["content_preview"] = content[:200]
    return data


@router.get("")
def list_artifacts(request: Request, project_id: int | None = None,
                   conversation_id: int | None = None,
                   type: str | None = None, q: str | None = None):
    user = current_user(request)
    sql = "SELECT * FROM artifacts WHERE owner_id = ?"
    params: list = [user["id"]]
    if project_id is not None:
        sql += " AND project_id = ?"
        params.append(project_id)
    if conversation_id is not None:
        sql += " AND conversation_id = ?"
        params.append(conversation_id)
    if type:
        sql += " AND type = ?"
        params.append(type)
    if q:
        sql += " AND (name LIKE ? OR content LIKE ?)"
        params.extend([f"%{q}%", f"%{q}%"])
    sql += " ORDER BY updated_at DESC"
    rows = db.query_all(sql, tuple(params))
    return {"artifacts": [_artifact_dict(r, with_content=False) for r in rows]}


@router.post("", status_code=201)
def create_artifact(payload: ArtifactIn, request: Request):
    user = current_user(request)
    _validate_links(user, payload.project_id, payload.conversation_id)
    try:
        check_storage_quota(user, len(payload.content.encode("utf-8")))
    except QuotaExceeded as exc:
        raise HTTPException(status_code=429, detail=exc.message) from exc
    now = now_iso()
    artifact_id = db.execute(
        "INSERT INTO artifacts"
        " (workspace_id, owner_id, project_id, conversation_id, type, name,"
        "  content, storage_path, version, created_at, updated_at)"
        " VALUES (?, ?, ?, ?, ?, ?, ?, NULL, 1, ?, ?)",
        (workspace_of(user), user["id"], payload.project_id,
         payload.conversation_id, payload.type.strip() or "document",
         payload.name.strip(), payload.content, now, now),
    )
    artifact = db.query_one("SELECT * FROM artifacts WHERE id = ?", (artifact_id,))
    return {"artifact": _artifact_dict(artifact)}


@router.get("/{artifact_id}")
def get_artifact(artifact_id: int, request: Request):
    _, artifact = _own_artifact(request, artifact_id)
    return {"artifact": _artifact_dict(artifact)}


@router.put("/{artifact_id}")
def update_artifact(artifact_id: int, payload: ArtifactUpdate, request: Request):
    user, artifact = _own_artifact(request, artifact_id)
    _validate_links(user, payload.project_id, payload.conversation_id)
    new_name = payload.name.strip() if payload.name else artifact["name"]
    new_type = (payload.type.strip() if payload.type else artifact["type"]) or "document"
    new_content = payload.content if payload.content is not None else (artifact["content"] or "")
    delta = len(new_content.encode("utf-8")) - len((artifact["content"] or "").encode("utf-8"))
    try:
        check_storage_quota(user, delta)
    except QuotaExceeded as exc:
        raise HTTPException(status_code=429, detail=exc.message) from exc
    now = now_iso()
    # Snapshot da versão anterior antes de sobrescrever.
    db.execute(
        "INSERT INTO artifact_versions (artifact_id, version, name, type, content, created_at)"
        " VALUES (?, ?, ?, ?, ?, ?)",
        (artifact_id, artifact["version"], artifact["name"], artifact["type"],
         artifact["content"], now),
    )
    db.execute(
        "UPDATE artifacts SET name = ?, type = ?, content = ?,"
        " project_id = ?, conversation_id = ?, version = version + 1,"
        " updated_at = ? WHERE id = ? AND owner_id = ?",
        (new_name, new_type, new_content,
         payload.project_id if payload.project_id is not None else artifact["project_id"],
         payload.conversation_id if payload.conversation_id is not None else artifact["conversation_id"],
         now, artifact_id, user["id"]),
    )
    updated = db.query_one("SELECT * FROM artifacts WHERE id = ?", (artifact_id,))
    return {"artifact": _artifact_dict(updated)}


@router.delete("/{artifact_id}")
def delete_artifact(artifact_id: int, request: Request):
    user, artifact = _own_artifact(request, artifact_id)
    storage_path = artifact["storage_path"]
    db.execute("DELETE FROM artifact_versions WHERE artifact_id = ?", (artifact_id,))
    db.execute(
        "DELETE FROM artifacts WHERE id = ? AND owner_id = ?",
        (artifact_id, user["id"]),
    )
    if storage_path and not db.query_one(
            "SELECT id FROM artifacts WHERE storage_path = ?",
            (storage_path,)):
        path = resolve_storage_path(get_settings(request), storage_path)
        if path:
            path.unlink(missing_ok=True)
    return {"ok": True}


@router.post("/{artifact_id}/duplicate", status_code=201)
def duplicate_artifact(artifact_id: int, request: Request):
    user, artifact = _own_artifact(request, artifact_id)
    try:
        check_storage_quota(user, 0 if artifact["storage_path"] else
                            len((artifact["content"] or "").encode("utf-8")))
    except QuotaExceeded as exc:
        raise HTTPException(status_code=429, detail=exc.message) from exc
    now = now_iso()
    new_id = db.execute(
        "INSERT INTO artifacts"
        " (workspace_id, owner_id, project_id, conversation_id, type, name,"
        "  content, storage_path, version, created_at, updated_at)"
        " VALUES (?, ?, ?, ?, ?, ?, ?, NULL, 1, ?, ?)",
        (artifact["workspace_id"], user["id"], artifact["project_id"],
         artifact["conversation_id"], artifact["type"],
         f"{artifact['name']} (cópia)", artifact["content"], now, now),
    )
    if artifact["storage_path"]:
        db.execute("UPDATE artifacts SET storage_path = ?, size_bytes = ?"
                   " WHERE id = ?", (artifact["storage_path"],
                                     artifact["size_bytes"], new_id))
    copy = db.query_one("SELECT * FROM artifacts WHERE id = ?", (new_id,))
    return {"artifact": _artifact_dict(copy)}


@router.get("/{artifact_id}/versions")
def list_artifact_versions(artifact_id: int, request: Request):
    _own_artifact(request, artifact_id)
    rows = db.query_all(
        "SELECT id, version, name, type, content, created_at"
        " FROM artifact_versions WHERE artifact_id = ? ORDER BY version DESC",
        (artifact_id,),
    )
    return {"versions": [dict(r) for r in rows]}


@router.get("/{artifact_id}/download")
def download_artifact(artifact_id: int, request: Request):
    _, artifact = _own_artifact(request, artifact_id)
    name = artifact["name"].strip() or "artefato"
    if "." not in name:
        name = f"{name}.{_TYPE_EXTENSIONS.get(artifact['type'], 'txt')}"
    safe_name = re.sub(r"[^A-Za-z0-9._-]+", "-", name).strip("-") or "artefato.txt"
    if artifact["storage_path"]:
        path = resolve_storage_path(get_settings(request),
                                    artifact["storage_path"])
        if path is None:
            raise HTTPException(status_code=404,
                                detail="Arquivo do artefato não encontrado.")
        return FileResponse(path, filename=safe_name)
    media_type = "text/html" if artifact["type"] == "html" else "text/plain"
    return Response(
        content=(artifact["content"] or "").encode("utf-8"),
        media_type=f"{media_type}; charset=utf-8",
        headers={"Content-Disposition": f'attachment; filename="{safe_name}"'},
    )


def _markdown_to_html(md: str, title: str) -> str:
    """Conversão Markdown mínima e segura (escape primeiro) p/ exportar."""
    out, in_list = [], False
    for raw in md.splitlines():
        line = raw.rstrip()
        esc = html_lib.escape(line)
        esc = re.sub(r"\*\*(.+?)\*\*", r"<strong>\1</strong>", esc)
        esc = re.sub(r"`([^`]+)`", r"<code>\1</code>", esc)
        heading = re.match(r"^(#{1,4})\s+(.*)$", line)
        if heading:
            if in_list:
                out.append("</ul>")
                in_list = False
            level = len(heading.group(1))
            text = html_lib.escape(heading.group(2))
            out.append(f"<h{level}>{text}</h{level}>")
        elif re.match(r"^\s*[-*]\s+", line):
            if not in_list:
                out.append("<ul>")
                in_list = True
            item = re.sub(r"^\s*[-*]\s+", "", esc)
            item = re.sub(r"^\[ \]\s*", "☐ ", item)
            out.append(f"<li>{item}</li>")
        elif line.strip().startswith(">"):
            if in_list:
                out.append("</ul>")
                in_list = False
            out.append(
                f"<blockquote>{html_lib.escape(line.strip()[1:].strip())}</blockquote>")
        elif line.strip():
            if in_list:
                out.append("</ul>")
                in_list = False
            out.append(f"<p>{esc}</p>")
    if in_list:
        out.append("</ul>")
    body = "\n".join(out)
    return (
        "<!DOCTYPE html>\n<html lang=\"pt-BR\"><head><meta charset=\"UTF-8\">"
        f"<title>{html_lib.escape(title)}</title>"
        "<style>body{font-family:system-ui,sans-serif;max-width:760px;"
        "margin:40px auto;padding:0 20px;line-height:1.65;color:#161a26}"
        "code{background:#eef0f6;padding:2px 6px;border-radius:6px}"
        "blockquote{border-left:4px solid #8366ff;margin:0;padding:4px 16px;"
        "color:#444}</style></head><body>\n" + body + "\n</body></html>\n"
    )


@router.get("/{artifact_id}/export")
def export_artifact(artifact_id: int, request: Request, format: str = "md"):
    """Exporta documento editável: format=md|txt|html."""
    _, artifact = _own_artifact(request, artifact_id)
    fmt = format.strip().lower()
    if fmt not in ("md", "txt", "html"):
        raise HTTPException(status_code=422,
                            detail="format inválido. Use md, txt ou html.")
    content = artifact["content"] or ""
    base = re.sub(r"[^A-Za-z0-9._-]+", "-",
                  artifact["name"].strip()).strip("-") or "documento"
    if fmt == "html":
        body = _markdown_to_html(content, artifact["name"])
        media = "text/html; charset=utf-8"
    elif fmt == "txt":
        body = re.sub(r"^#{1,6}\s+", "", content, flags=re.M)
        body = body.replace("**", "")
        media = "text/plain; charset=utf-8"
    else:
        body, media = content, "text/markdown; charset=utf-8"
    return Response(
        content=body.encode("utf-8"), media_type=media,
        headers={"Content-Disposition":
                 f'attachment; filename="{base}.{fmt}"'},
    )
