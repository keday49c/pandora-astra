"""Pandora Canvas + Brand Kit (seções 15, 47 e 48): API de designs.

Integração (app/main.py, outra frente): importar ``design`` de
``.routers`` e ``app.include_router(design.router)``. O editor visual
standalone fica em ``frontend/assets/canvas-editor.html`` (servido pelo
mount /assets já existente) e consome esta API com o cookie de sessão.

Tudo autenticado e isolado por dono (design/kit de outro usuário = 404).
Exportar não consome cota de IA (só ledger de métrica); gerar cartaz por
prompt consome 1 mensagem da cota diária de IA do plano. Sem Pillow no
servidor, PNG/JPG/WEBP respondem 503 honesto (SVG/PDF seguem reais).
"""
from __future__ import annotations

import json
import re
import unicodedata

from fastapi import APIRouter, HTTPException, Request
from fastapi.responses import Response
from pydantic import BaseModel, Field

from ..deps import current_user, get_settings, workspace_of
from ..services import design as design_service
from ..services import governor
from ..services.design import (BrandKitNotFound, DesignAIUnavailable,
                               DesignNotFound, DesignQuotaExceeded,
                               PngUnavailable)
from ..services.quotas import QuotaExceeded, reserve_daily_kind

router = APIRouter(prefix="/api/v1/design", tags=["design"])


class DesignIn(BaseModel):
    name: str = Field(min_length=1, max_length=160)
    format: str = Field(default=design_service.DEFAULT_FORMAT, max_length=40)
    canvas: dict | None = None


class DesignPatch(BaseModel):
    name: str | None = Field(default=None, min_length=1, max_length=160)
    format: str | None = Field(default=None, max_length=40)
    canvas: dict | None = None


class BrandKitIn(BaseModel):
    name: str = Field(min_length=1, max_length=160)
    slogan: str = Field(default="", max_length=200)
    description: str = Field(default="", max_length=2000)
    mission: str = Field(default="", max_length=1000)
    audience: str = Field(default="", max_length=500)
    colors: dict = Field(default_factory=dict)
    fonts: dict = Field(default_factory=dict)
    tone: str = Field(default="", max_length=200)
    image_style: str = Field(default="", max_length=500)
    restrictions: str = Field(default="", max_length=1000)
    logo: str | None = None


class ApplyBrandKitIn(BaseModel):
    brand_kit_id: int


class GeneratePosterIn(BaseModel):
    prompt: str = Field(min_length=3, max_length=2000)
    format: str = Field(default=design_service.DEFAULT_FORMAT, max_length=40)
    name: str | None = Field(default=None, max_length=160)
    brand_kit_id: int | None = None
    direction: str = Field(default="CUSTOM", max_length=30)


def _call(fn, *args, **kwargs):
    try:
        return fn(*args, **kwargs)
    except (DesignNotFound, BrandKitNotFound) as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except DesignQuotaExceeded as exc:
        raise HTTPException(status_code=429, detail=exc.message) from exc
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc


def _safe_filename(title: str, extension: str) -> str:
    ascii_title = unicodedata.normalize("NFKD", title or "design")
    ascii_title = ascii_title.encode("ascii", "ignore").decode("ascii")
    base = re.sub(r"[^A-Za-z0-9._-]+", "-", ascii_title).strip("-._")
    return f"{base or 'design'}.{extension}"


# ---------------------------------------------------------------------------
# Catálogo / uso
# ---------------------------------------------------------------------------
@router.get("/formats")
def list_formats(request: Request):
    current_user(request)
    return {"formats": [{"id": fid, **spec}
                        for fid, spec in design_service.FORMATS.items()],
            "directions": design_service.DIRECTIONS,
            "export_formats": list(design_service.EXPORT_FORMATS),
            "png_available": design_service._pillow() is not None}


@router.get("/usage")
def get_usage(request: Request):
    user = current_user(request)
    return design_service.usage(user)


# ---------------------------------------------------------------------------
# Designs
# ---------------------------------------------------------------------------
@router.post("/designs", status_code=201)
def create_design(payload: DesignIn, request: Request):
    user = current_user(request)
    return _call(design_service.create_design, user, workspace_of(user),
                 payload.name, payload.format, payload.canvas)


@router.get("/designs")
def list_designs(request: Request):
    user = current_user(request)
    return {"designs": design_service.list_designs(user)}


@router.get("/designs/{design_id}")
def get_design(design_id: int, request: Request):
    user = current_user(request)
    return _call(design_service.get_design, user, design_id)


@router.put("/designs/{design_id}")
@router.patch("/designs/{design_id}")
def update_design(design_id: int, payload: DesignPatch, request: Request):
    user = current_user(request)
    return _call(design_service.update_design, user, design_id,
                 name=payload.name, fmt=payload.format,
                 canvas_raw=payload.canvas)


@router.delete("/designs/{design_id}")
def delete_design(design_id: int, request: Request):
    user = current_user(request)
    _call(design_service.delete_design, user, design_id)
    return {"deleted": True, "id": design_id}


@router.post("/designs/{design_id}/duplicate", status_code=201)
def duplicate_design(design_id: int, request: Request):
    user = current_user(request)
    return _call(design_service.duplicate_design, user, workspace_of(user),
                 design_id)


@router.get("/designs/{design_id}/export")
def export_design(design_id: int, request: Request, format: str = "png",
                  scale: float = 1.0):
    user = current_user(request)
    design = _call(design_service.get_design, user, design_id)
    try:
        with governor.slot("render", get_settings(request).data_dir,
                           timeout=15, caller="design_export", ceiling=4):
            data, media_type, extension = design_service.export_design(
                design["canvas"], format, scale)
    except PngUnavailable as exc:
        raise HTTPException(status_code=503, detail=str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    try:
        reserve_daily_kind(get_settings(request), user, workspace_of(user),
                           "design_export", "exportações de design",
                           {"design_id": design_id, "format": extension,
                            "bytes": len(data)}, multiplier=10)
    except QuotaExceeded as exc:
        raise HTTPException(status_code=429, detail=exc.message) from exc
    return Response(
        content=data, media_type=media_type,
        headers={"Content-Disposition":
                 f'attachment; filename="{_safe_filename(design["name"], extension)}"'})


@router.get("/designs/{design_id}/quality")
def design_quality(design_id: int, request: Request):
    user = current_user(request)
    design = _call(design_service.get_design, user, design_id)
    return design_service.quality_report(design["canvas"])


@router.post("/designs/{design_id}/apply-brand-kit")
def apply_brand_kit(design_id: int, payload: ApplyBrandKitIn,
                    request: Request):
    user = current_user(request)
    return _call(design_service.apply_brand_kit, user, design_id,
                 payload.brand_kit_id)


@router.post("/generate-poster", status_code=201)
async def generate_poster(payload: GeneratePosterIn, request: Request):
    user = current_user(request)
    try:
        async with governor.async_slot(
                "documents", get_settings(request).data_dir, timeout=30,
                caller="design_poster", ceiling=4):
            return await design_service.generate_poster(
                get_settings(request), user, workspace_of(user),
                payload.prompt, fmt=payload.format, name=payload.name,
                brand_kit_id=payload.brand_kit_id,
                direction=payload.direction)
    except (DesignNotFound, BrandKitNotFound) as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except DesignQuotaExceeded as exc:
        raise HTTPException(status_code=429, detail=exc.message) from exc
    except DesignAIUnavailable as exc:
        raise HTTPException(status_code=503, detail=str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc


# ---------------------------------------------------------------------------
# Brand kits
# ---------------------------------------------------------------------------
@router.post("/brand-kits", status_code=201)
def create_brand_kit(payload: BrandKitIn, request: Request):
    user = current_user(request)
    return _call(design_service.create_brand_kit, user, workspace_of(user),
                 payload.model_dump())


@router.get("/brand-kits")
def list_brand_kits(request: Request):
    user = current_user(request)
    return {"brand_kits": design_service.list_brand_kits(user)}


@router.post("/brand-kits/import", status_code=201)
def import_brand_kit(payload: BrandKitIn, request: Request):
    """Importa identidade visual exportada (JSON) como novo kit."""
    user = current_user(request)
    return _call(design_service.create_brand_kit, user, workspace_of(user),
                 payload.model_dump())


@router.get("/brand-kits/{kit_id}")
def get_brand_kit(kit_id: int, request: Request):
    user = current_user(request)
    return _call(design_service.get_brand_kit, user, kit_id)


@router.put("/brand-kits/{kit_id}")
@router.patch("/brand-kits/{kit_id}")
def update_brand_kit(kit_id: int, payload: BrandKitIn, request: Request):
    user = current_user(request)
    return _call(design_service.update_brand_kit, user, kit_id,
                 payload.model_dump())


@router.delete("/brand-kits/{kit_id}")
def delete_brand_kit(kit_id: int, request: Request):
    user = current_user(request)
    _call(design_service.delete_brand_kit, user, kit_id)
    return {"deleted": True, "id": kit_id}


@router.get("/brand-kits/{kit_id}/export")
def export_brand_kit(kit_id: int, request: Request):
    user = current_user(request)
    kit = _call(design_service.get_brand_kit, user, kit_id)
    data = {k: v for k, v in kit.items()
            if k not in ("id", "created_at", "updated_at")}
    return Response(
        content=json.dumps(data, ensure_ascii=False, indent=2).encode("utf-8"),
        media_type="application/json",
        headers={"Content-Disposition":
                 f'attachment; filename="{_safe_filename(kit["name"], "brand-kit.json")}"'})
