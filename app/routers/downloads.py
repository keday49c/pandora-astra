"""Download público do instalador Windows (metadados + arquivo)."""
from __future__ import annotations

from fastapi import APIRouter, HTTPException, Request
from fastapi.responses import FileResponse

from ..deps import get_settings
from ..services import downloads as downloads_service

router = APIRouter(prefix="/api/v1/downloads", tags=["downloads"])


@router.get("/windows")
def windows_info(request: Request):
    """Versão, tamanho e SHA-256 reais do instalador publicado."""
    return downloads_service.windows_download_info(get_settings(request))


@router.api_route("/windows/file", methods=["GET", "HEAD"])
def windows_file(request: Request):
    settings = get_settings(request)
    artifact = downloads_service.find_windows_artifact(settings)
    if artifact is None:
        raise HTTPException(
            status_code=404,
            detail="Instalador Windows ainda não publicado nesta instância.")
    info = downloads_service.windows_download_info(settings)
    media = ("application/octet-stream" if artifact["kind"] == "inno-setup-exe"
             else "application/zip")
    return FileResponse(
        artifact["path"], media_type=media, filename=artifact["path"].name,
        headers={"X-Checksum-SHA256": info["sha256"],
                 "Cache-Control": "no-store"})
