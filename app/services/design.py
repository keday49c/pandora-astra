"""Pandora Canvas + Design Intelligence + Brand Kit (seções 15, 47 e 48).

Design = documento editável em JSON (canvas): dimensões, fundo (cor,
gradiente ou imagem) e elementos em camadas (texto, forma, linha,
imagem), cada um com posição/tamanho/rotação/opacidade/bloqueio/
visibilidade. Brand Kit = identidade visual reutilizável (nome, slogan,
cores, fontes, tom...) aplicável a um design. As tabelas são criadas de
forma aditiva e idempotente por este módulo (CREATE TABLE IF NOT
EXISTS), como em prompt_library — sem exigir alteração em app/db.py.

Exportação por código, sem serviço externo:
- SVG: gerado do JSON (vetor, texto e imagem incorporada/referenciada);
- PNG/JPG/WEBP: renderização própria com Pillow quando disponível;
  sem Pillow, ``PngUnavailable`` (o router responde 503 honesto);
- PDF: gerador próprio (stdlib), página no tamanho do canvas, formas,
  gradiente axial, texto e imagens raster incorporadas.

Imagem de elemento: ``data:image/...;base64,...`` (incorporada em todas
as exportações) ou URL https (referenciada no SVG; NÃO é baixada pelo
servidor — anti-SSRF —, então PNG/PDF desenham um marcador honesto no
lugar). Nada é simulado: sem IA configurada, gerar cartaz levanta
``DesignAIUnavailable`` (503) e nenhuma cota é consumida.

Cotas (backend, por plano, sem trava global): teto de designs e de
brand kits por plano; bytes dos designs/kits contam contra
``plans.storage_bytes`` junto do uso já medido por
services.quotas.storage_used_bytes; geração de cartaz por IA consome a
cota diária de IA do plano (mesma do chat), registrada no ledger só
após sucesso.
"""
from __future__ import annotations

import base64
import io
import json
import math
import re
import uuid
import zlib
from pathlib import Path
from xml.sax.saxutils import escape as xml_escape

from .. import db
from ..config import Settings
from ..security import now_iso
from . import ai as ai_service
from .quotas import (QuotaExceeded, check_ai_quota, plan_for_user,
                     record_usage, storage_used_bytes, effective_plan_id)

# ---------------------------------------------------------------------------
# Formatos (seção 15) e direções visuais (seção 47)
# ---------------------------------------------------------------------------
FORMATS: dict[str, dict] = {
    "post_quadrado": {"name": "Post quadrado (Instagram/Facebook)",
                      "width": 1080, "height": 1080},
    "post_retrato": {"name": "Post retrato 4:5", "width": 1080, "height": 1350},
    "story": {"name": "Story/Reels 9:16", "width": 1080, "height": 1920},
    "capa_facebook": {"name": "Capa de Facebook", "width": 1640, "height": 924},
    "capa_youtube": {"name": "Capa de YouTube", "width": 2560, "height": 1440},
    "miniatura": {"name": "Miniatura de vídeo 16:9", "width": 1280, "height": 720},
    "banner_linkedin": {"name": "Banner de LinkedIn", "width": 1584, "height": 396},
    "cartaz_a4": {"name": "Cartaz A4 (150 dpi)", "width": 1240, "height": 1754},
    "apresentacao": {"name": "Apresentação 16:9", "width": 1920, "height": 1080},
    "logo": {"name": "Logo quadrado", "width": 1024, "height": 1024},
    "cartao": {"name": "Cartão de visita", "width": 1050, "height": 600},
}
DEFAULT_FORMAT = "post_quadrado"

DIRECTIONS = [
    "MINIMAL", "PREMIUM", "CORPORATE", "EDITORIAL", "FUTURISTIC", "LUXURY",
    "CREATIVE", "INDUSTRIAL", "ELEGANT", "PLAYFUL", "TECHNOLOGY",
    "BRUTALIST", "GLASS", "DARK_PROFESSIONAL", "LIGHT_PROFESSIONAL", "CUSTOM",
]
# Paleta/layout determinísticos por direção (usados no cartaz por IA
# quando não há brand kit): fundo, destaque, texto.
_DIRECTION_PALETTES = {
    "MINIMAL": ("#FFFFFF", "#111111", "#111111"),
    "PREMIUM": ("#0B0B10", "#C9A227", "#F5F0E1"),
    "CORPORATE": ("#0F2A4A", "#2E7CD6", "#FFFFFF"),
    "EDITORIAL": ("#F7F3EC", "#B3392E", "#1A1A1A"),
    "FUTURISTIC": ("#080A10", "#32D5FF", "#F4F6FC"),
    "LUXURY": ("#101010", "#D4AF37", "#F5EFE0"),
    "CREATIVE": ("#2B1055", "#FF6EC7", "#FFFFFF"),
    "INDUSTRIAL": ("#1C1C1E", "#FF8C1A", "#F2F2F2"),
    "ELEGANT": ("#F4EFE8", "#8A6D4B", "#2E2A26"),
    "PLAYFUL": ("#FFF3D6", "#FF5A5F", "#263238"),
    "TECHNOLOGY": ("#0A1128", "#8366FF", "#F4F6FC"),
    "BRUTALIST": ("#F2F2F2", "#000000", "#000000"),
    "GLASS": ("#101826", "#7DD3FC", "#F8FAFC"),
    "DARK_PROFESSIONAL": ("#0E111B", "#8366FF", "#F4F6FC"),
    "LIGHT_PROFESSIONAL": ("#FFFFFF", "#4F46E5", "#111827"),
    "CUSTOM": ("#0E111B", "#8366FF", "#F4F6FC"),
}

MAX_CANVAS_DIM = 4096
MIN_CANVAS_DIM = 16
MAX_ELEMENTS = 200
MAX_TEXT_CHARS = 2_000
MAX_NAME_CHARS = 160
MAX_CANVAS_BYTES = 2 * 1024 * 1024
MAX_LOGO_BYTES = 512 * 1024
ELEMENT_TYPES = {"text", "rect", "circle", "triangle", "line", "image"}
SHAPE_TYPES = {"rect", "circle", "triangle"}

DESIGN_LIMITS_BY_PLAN = {"free": 10, "starter": 50, "creator": 200,
                         "pro": 500, "ultra": 2_000, "business": 5_000}
BRAND_KIT_LIMITS_BY_PLAN = {"free": 1, "starter": 3, "creator": 10,
                            "pro": 25, "ultra": 100, "business": 250}
DEFAULT_DESIGN_LIMIT = 10
DEFAULT_BRAND_KIT_LIMIT = 1

_HEX_RE = re.compile(r"^#(?:[0-9a-fA-F]{3}|[0-9a-fA-F]{6}|[0-9a-fA-F]{8})$")
_DATA_IMG_RE = re.compile(
    r"^data:image/(png|jpeg|jpg|webp|gif|svg\+xml);base64,([A-Za-z0-9+/=]+)$")

_SCHEMA = (
    "CREATE TABLE IF NOT EXISTS designs ("
    " id INTEGER PRIMARY KEY AUTOINCREMENT,"
    " workspace_id INTEGER NOT NULL REFERENCES workspaces(id),"
    " owner_id INTEGER NOT NULL REFERENCES users(id),"
    " name TEXT NOT NULL,"
    " format TEXT NOT NULL DEFAULT 'post_quadrado',"
    " canvas TEXT NOT NULL,"
    " brand_kit_id INTEGER,"
    " source TEXT NOT NULL DEFAULT 'manual',"
    " size_bytes INTEGER NOT NULL DEFAULT 0,"
    " created_at TEXT NOT NULL,"
    " updated_at TEXT NOT NULL)",
    "CREATE INDEX IF NOT EXISTS idx_designs_owner"
    " ON designs(owner_id, updated_at)",
    "CREATE TABLE IF NOT EXISTS brand_kits ("
    " id INTEGER PRIMARY KEY AUTOINCREMENT,"
    " workspace_id INTEGER NOT NULL REFERENCES workspaces(id),"
    " owner_id INTEGER NOT NULL REFERENCES users(id),"
    " name TEXT NOT NULL,"
    " data TEXT NOT NULL,"
    " size_bytes INTEGER NOT NULL DEFAULT 0,"
    " created_at TEXT NOT NULL,"
    " updated_at TEXT NOT NULL)",
    "CREATE INDEX IF NOT EXISTS idx_brand_kits_owner"
    " ON brand_kits(owner_id, updated_at)",
)


class DesignNotFound(Exception):
    pass


class BrandKitNotFound(Exception):
    pass


class DesignQuotaExceeded(Exception):
    def __init__(self, message: str):
        super().__init__(message)
        self.message = message


class PngUnavailable(Exception):
    """Pillow ausente no servidor: PNG/JPG/WEBP indisponíveis (503)."""


class DesignAIUnavailable(Exception):
    """IA não configurada/indisponível para gerar o cartaz (503)."""


def ensure_schema() -> None:
    for statement in _SCHEMA:
        db.execute(statement)


# ---------------------------------------------------------------------------
# Validação/normalização do canvas
# ---------------------------------------------------------------------------
def _num(value, default: float, lo: float, hi: float) -> float:
    try:
        number = float(value)
    except (TypeError, ValueError):
        return default
    if not math.isfinite(number):
        return default
    return max(lo, min(hi, number))


def _color(value, default: str = "#000000") -> str:
    if isinstance(value, str) and _HEX_RE.match(value.strip()):
        return value.strip().upper()
    return default


def _clean_image_src(src) -> str:
    if not isinstance(src, str) or not src:
        raise ValueError("Elemento de imagem precisa de 'src' (data URI ou URL https).")
    if src.startswith("https://") and len(src) <= 2048 and '"' not in src \
            and "<" not in src and " " not in src:
        return src
    match = _DATA_IMG_RE.match(src)
    if match:
        try:
            raw = base64.b64decode(match.group(2), validate=True)
        except Exception as exc:
            raise ValueError("Imagem embutida inválida (base64).") from exc
        if len(raw) > MAX_CANVAS_BYTES:
            raise ValueError("Imagem embutida acima do limite do design.")
        return src
    raise ValueError(
        "Imagem deve ser data:image/...;base64,... ou URL https://.")


def normalize_element(raw, index: int) -> dict:
    if not isinstance(raw, dict):
        raise ValueError(f"Elemento {index + 1} inválido.")
    etype = str(raw.get("type") or "").strip().lower()
    if etype not in ELEMENT_TYPES:
        raise ValueError(
            f"Tipo de elemento não suportado: {etype or '(vazio)'}. "
            f"Use: {', '.join(sorted(ELEMENT_TYPES))}.")
    el = {
        "id": str(raw.get("id") or uuid.uuid4().hex[:12])[:64],
        "type": etype,
        "name": str(raw.get("name") or etype)[:80],
        "x": _num(raw.get("x"), 0, -MAX_CANVAS_DIM, MAX_CANVAS_DIM * 2),
        "y": _num(raw.get("y"), 0, -MAX_CANVAS_DIM, MAX_CANVAS_DIM * 2),
        "width": _num(raw.get("width"), 200, 1, MAX_CANVAS_DIM * 2),
        "height": _num(raw.get("height"), 100, 1, MAX_CANVAS_DIM * 2),
        "rotation": _num(raw.get("rotation"), 0, -360, 360),
        "opacity": _num(raw.get("opacity"), 1, 0, 1),
        "locked": bool(raw.get("locked", False)),
        "hidden": bool(raw.get("hidden", False)),
    }
    if raw.get("role"):
        el["role"] = str(raw["role"])[:40]
    if etype == "text":
        text = str(raw.get("text") or "")
        if len(text) > MAX_TEXT_CHARS:
            raise ValueError(f"Texto acima de {MAX_TEXT_CHARS} caracteres.")
        el.update({
            "text": text,
            "font_family": str(raw.get("font_family") or "Inter")[:60],
            "font_size": _num(raw.get("font_size"), 48, 6, 800),
            "font_weight": "bold" if str(raw.get("font_weight")) in
                           ("bold", "700", "800", "900") else "normal",
            "fill": _color(raw.get("fill"), "#FFFFFF"),
            "align": raw.get("align") if raw.get("align") in
                     ("left", "center", "right") else "left",
            "line_height": _num(raw.get("line_height"), 1.15, 0.8, 3),
        })
    elif etype in SHAPE_TYPES or etype == "line":
        el.update({
            "fill": _color(raw.get("fill"), "#8366FF"),
            "stroke": _color(raw.get("stroke"), "#000000")
                      if raw.get("stroke") else None,
            "stroke_width": _num(raw.get("stroke_width"), 0, 0, 100),
            "corner_radius": _num(raw.get("corner_radius"), 0, 0, 500),
        })
        if etype == "line" and not el["stroke"]:
            el["stroke"] = el["fill"]
            el["stroke_width"] = el["stroke_width"] or 4
    elif etype == "image":
        el["src"] = _clean_image_src(raw.get("src"))
        el["corner_radius"] = _num(raw.get("corner_radius"), 0, 0, 500)
    return el


def normalize_canvas(raw, fmt: str | None = None) -> dict:
    """Canvas validado/normalizado ou ValueError (422 no router)."""
    if raw is None:
        raw = {}
    if not isinstance(raw, dict):
        raise ValueError("Canvas deve ser um objeto JSON.")
    spec = FORMATS.get(fmt or "", {})
    width = int(_num(raw.get("width"), spec.get("width", 1080),
                     MIN_CANVAS_DIM, MAX_CANVAS_DIM))
    height = int(_num(raw.get("height"), spec.get("height", 1080),
                      MIN_CANVAS_DIM, MAX_CANVAS_DIM))
    bg_raw = raw.get("background") if isinstance(raw.get("background"), dict) else {}
    background: dict = {"color": _color(bg_raw.get("color"), "#0E111B")}
    gradient = bg_raw.get("gradient")
    if isinstance(gradient, dict) and gradient.get("from") and gradient.get("to"):
        background["gradient"] = {
            "from": _color(gradient["from"], "#0E111B"),
            "to": _color(gradient["to"], "#8366FF"),
            "angle": _num(gradient.get("angle"), 135, 0, 360),
        }
    if bg_raw.get("image"):
        background["image"] = _clean_image_src(bg_raw["image"])
    elements_raw = raw.get("elements") or []
    if not isinstance(elements_raw, list):
        raise ValueError("'elements' deve ser uma lista (camadas, de trás para frente).")
    if len(elements_raw) > MAX_ELEMENTS:
        raise ValueError(f"Máximo de {MAX_ELEMENTS} elementos por design.")
    canvas = {
        "width": width, "height": height, "background": background,
        "elements": [normalize_element(el, i)
                     for i, el in enumerate(elements_raw)],
    }
    if len(json.dumps(canvas).encode("utf-8")) > MAX_CANVAS_BYTES:
        raise ValueError(
            f"Design acima de {MAX_CANVAS_BYTES // (1024 * 1024)} MB "
            "(reduza imagens embutidas).")
    return canvas


def empty_canvas(fmt: str = DEFAULT_FORMAT) -> dict:
    spec = FORMATS.get(fmt, FORMATS[DEFAULT_FORMAT])
    return normalize_canvas({
        "width": spec["width"], "height": spec["height"],
        "background": {"gradient": {"from": "#0E111B", "to": "#2A1B5E",
                                    "angle": 135}},
        "elements": [{
            "type": "text", "name": "Título", "text": "Seu título aqui",
            "x": spec["width"] * 0.08, "y": spec["height"] * 0.38,
            "width": spec["width"] * 0.84, "height": spec["height"] * 0.24,
            "font_size": max(32, spec["width"] // 14),
            "font_weight": "bold", "fill": "#F4F6FC", "align": "center",
        }],
    }, fmt)


def _clean_name(name: str, label: str = "Nome") -> str:
    clean = (name or "").strip()
    if not clean:
        raise ValueError(f"{label} é obrigatório.")
    if len(clean) > MAX_NAME_CHARS:
        raise ValueError(f"{label} acima de {MAX_NAME_CHARS} caracteres.")
    return clean


# ---------------------------------------------------------------------------
# Cotas / armazenamento
# ---------------------------------------------------------------------------
def design_limit(user) -> int:
    return DESIGN_LIMITS_BY_PLAN.get(effective_plan_id(user), DEFAULT_DESIGN_LIMIT)


def brand_kit_limit(user) -> int:
    return BRAND_KIT_LIMITS_BY_PLAN.get(effective_plan_id(user),
                                        DEFAULT_BRAND_KIT_LIMIT)


def design_storage_bytes(user_id: int) -> int:
    ensure_schema()
    row = db.query_one(
        "SELECT (SELECT COALESCE(SUM(size_bytes),0) FROM designs"
        "         WHERE owner_id = ?)"
        "     + (SELECT COALESCE(SUM(size_bytes),0) FROM brand_kits"
        "         WHERE owner_id = ?) AS total", (user_id, user_id))
    return int(row["total"])


def _check_storage(user, delta_bytes: int) -> None:
    plan = plan_for_user(user)
    used = storage_used_bytes(user["id"]) + design_storage_bytes(user["id"])
    if used + delta_bytes > plan["storage_bytes"]:
        raise DesignQuotaExceeded(
            f"Limite de armazenamento do plano {plan['name']} atingido.")


def usage(user) -> dict:
    ensure_schema()
    designs = db.query_one(
        "SELECT COUNT(*) AS n FROM designs WHERE owner_id = ?",
        (user["id"],))["n"]
    kits = db.query_one(
        "SELECT COUNT(*) AS n FROM brand_kits WHERE owner_id = ?",
        (user["id"],))["n"]
    plan = plan_for_user(user)
    return {
        "plan_id": effective_plan_id(user),
        "designs": int(designs), "design_limit": design_limit(user),
        "brand_kits": int(kits), "brand_kit_limit": brand_kit_limit(user),
        "design_storage_bytes": design_storage_bytes(user["id"]),
        "storage_bytes_total": int(plan["storage_bytes"]),
        "png_available": _pillow() is not None,
    }


# ---------------------------------------------------------------------------
# CRUD de designs (isolado por dono)
# ---------------------------------------------------------------------------
def _design_dict(row) -> dict:
    return {
        "id": row["id"], "name": row["name"], "format": row["format"],
        "canvas": json.loads(row["canvas"]),
        "brand_kit_id": row["brand_kit_id"], "source": row["source"],
        "size_bytes": row["size_bytes"],
        "created_at": row["created_at"], "updated_at": row["updated_at"],
    }


def list_designs(user) -> list[dict]:
    ensure_schema()
    rows = db.query_all(
        "SELECT * FROM designs WHERE owner_id = ? ORDER BY updated_at DESC, id DESC",
        (user["id"],))
    return [_design_dict(r) for r in rows]


def get_design(user, design_id: int) -> dict:
    ensure_schema()
    row = db.query_one(
        "SELECT * FROM designs WHERE id = ? AND owner_id = ?",
        (design_id, user["id"]))
    if row is None:
        raise DesignNotFound("Design não encontrado.")
    return _design_dict(row)


def create_design(user, workspace_id: int, name: str, fmt: str,
                  canvas_raw, source: str = "manual",
                  brand_kit_id: int | None = None) -> dict:
    ensure_schema()
    name = _clean_name(name, "Nome do design")
    fmt = fmt if fmt in FORMATS else DEFAULT_FORMAT
    canvas = normalize_canvas(canvas_raw, fmt) if canvas_raw is not None \
        else empty_canvas(fmt)
    count = db.query_one(
        "SELECT COUNT(*) AS n FROM designs WHERE owner_id = ?",
        (user["id"],))["n"]
    if int(count) >= design_limit(user):
        raise DesignQuotaExceeded(
            f"Limite de designs do plano atingido ({design_limit(user)}). "
            "Apague um design ou faça upgrade.")
    payload = json.dumps(canvas, ensure_ascii=False)
    _check_storage(user, len(payload.encode("utf-8")))
    now = now_iso()
    design_id = db.execute(
        "INSERT INTO designs (workspace_id, owner_id, name, format, canvas,"
        " brand_kit_id, source, size_bytes, created_at, updated_at)"
        " VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
        (workspace_id, user["id"], name, fmt, payload, brand_kit_id,
         source, len(payload.encode("utf-8")), now, now))
    return get_design(user, design_id)


def update_design(user, design_id: int, *, name=None, fmt=None,
                  canvas_raw=None) -> dict:
    current = get_design(user, design_id)
    new_name = _clean_name(name, "Nome do design") if name is not None \
        else current["name"]
    new_fmt = fmt if fmt in FORMATS else current["format"]
    canvas = normalize_canvas(canvas_raw, new_fmt) \
        if canvas_raw is not None else current["canvas"]
    payload = json.dumps(canvas, ensure_ascii=False)
    _check_storage(user, len(payload.encode("utf-8")) - current["size_bytes"])
    db.execute(
        "UPDATE designs SET name = ?, format = ?, canvas = ?,"
        " size_bytes = ?, updated_at = ? WHERE id = ? AND owner_id = ?",
        (new_name, new_fmt, payload, len(payload.encode("utf-8")),
         now_iso(), design_id, user["id"]))
    return get_design(user, design_id)


def delete_design(user, design_id: int) -> None:
    get_design(user, design_id)
    db.execute("DELETE FROM designs WHERE id = ? AND owner_id = ?",
               (design_id, user["id"]))


def duplicate_design(user, workspace_id: int, design_id: int) -> dict:
    original = get_design(user, design_id)
    return create_design(user, workspace_id, f"{original['name']} (cópia)",
                         original["format"], original["canvas"],
                         source=original["source"],
                         brand_kit_id=original["brand_kit_id"])


# ---------------------------------------------------------------------------
# Brand Kit (seção 48)
# ---------------------------------------------------------------------------
_COLOR_ROLES = ("primary", "secondary", "accent", "background", "text")


def normalize_brand_kit(raw) -> dict:
    if not isinstance(raw, dict):
        raise ValueError("Brand kit deve ser um objeto JSON.")
    colors_raw = raw.get("colors") if isinstance(raw.get("colors"), dict) else {}
    defaults = {"primary": "#8366FF", "secondary": "#32D5FF",
                "accent": "#AD8BFF", "background": "#0E111B",
                "text": "#F4F6FC"}
    colors = {role: _color(colors_raw.get(role), defaults[role])
              for role in _COLOR_ROLES}
    fonts_raw = raw.get("fonts") if isinstance(raw.get("fonts"), dict) else {}
    kit = {
        "name": _clean_name(str(raw.get("name") or ""), "Nome da marca"),
        "slogan": str(raw.get("slogan") or "")[:200],
        "description": str(raw.get("description") or "")[:2000],
        "mission": str(raw.get("mission") or "")[:1000],
        "audience": str(raw.get("audience") or "")[:500],
        "colors": colors,
        "fonts": {
            "heading": str(fonts_raw.get("heading") or "Space Grotesk")[:60],
            "body": str(fonts_raw.get("body") or "Inter")[:60],
        },
        "tone": str(raw.get("tone") or "")[:200],
        "image_style": str(raw.get("image_style") or "")[:500],
        "restrictions": str(raw.get("restrictions") or "")[:1000],
        "logo": None,
    }
    if raw.get("logo"):
        logo = _clean_image_src(raw["logo"])
        if not logo.startswith("data:"):
            raise ValueError("Logotipo deve ser imagem embutida (data URI).")
        if len(logo) > MAX_LOGO_BYTES * 4 // 3 + 64:
            raise ValueError("Logotipo acima de 512 KB.")
        kit["logo"] = logo
    return kit


def _kit_dict(row) -> dict:
    data = json.loads(row["data"])
    data.update({"id": row["id"], "created_at": row["created_at"],
                 "updated_at": row["updated_at"]})
    return data


def list_brand_kits(user) -> list[dict]:
    ensure_schema()
    rows = db.query_all(
        "SELECT * FROM brand_kits WHERE owner_id = ?"
        " ORDER BY updated_at DESC, id DESC", (user["id"],))
    return [_kit_dict(r) for r in rows]


def get_brand_kit(user, kit_id: int) -> dict:
    ensure_schema()
    row = db.query_one(
        "SELECT * FROM brand_kits WHERE id = ? AND owner_id = ?",
        (kit_id, user["id"]))
    if row is None:
        raise BrandKitNotFound("Brand kit não encontrado.")
    return _kit_dict(row)


def create_brand_kit(user, workspace_id: int, raw) -> dict:
    ensure_schema()
    kit = normalize_brand_kit(raw)
    count = db.query_one(
        "SELECT COUNT(*) AS n FROM brand_kits WHERE owner_id = ?",
        (user["id"],))["n"]
    if int(count) >= brand_kit_limit(user):
        raise DesignQuotaExceeded(
            f"Limite de brand kits do plano atingido "
            f"({brand_kit_limit(user)}). Apague um kit ou faça upgrade.")
    payload = json.dumps(kit, ensure_ascii=False)
    _check_storage(user, len(payload.encode("utf-8")))
    now = now_iso()
    kit_id = db.execute(
        "INSERT INTO brand_kits (workspace_id, owner_id, name, data,"
        " size_bytes, created_at, updated_at) VALUES (?, ?, ?, ?, ?, ?, ?)",
        (workspace_id, user["id"], kit["name"], payload,
         len(payload.encode("utf-8")), now, now))
    return get_brand_kit(user, kit_id)


def update_brand_kit(user, kit_id: int, raw) -> dict:
    current = get_brand_kit(user, kit_id)
    merged = {k: v for k, v in current.items()
              if k not in ("id", "created_at", "updated_at")}
    if isinstance(raw, dict):
        merged.update(raw)
    kit = normalize_brand_kit(merged)
    payload = json.dumps(kit, ensure_ascii=False)
    db.execute(
        "UPDATE brand_kits SET name = ?, data = ?, size_bytes = ?,"
        " updated_at = ? WHERE id = ? AND owner_id = ?",
        (kit["name"], payload, len(payload.encode("utf-8")), now_iso(),
         kit_id, user["id"]))
    return get_brand_kit(user, kit_id)


def delete_brand_kit(user, kit_id: int) -> None:
    get_brand_kit(user, kit_id)
    db.execute("DELETE FROM brand_kits WHERE id = ? AND owner_id = ?",
               (kit_id, user["id"]))
    db.execute(
        "UPDATE designs SET brand_kit_id = NULL"
        " WHERE brand_kit_id = ? AND owner_id = ?", (kit_id, user["id"]))


def apply_brand_kit(user, design_id: int, kit_id: int) -> dict:
    """Aplica cores/fontes/assinatura do kit ao design (editável depois).

    Fundo vira gradiente background→primary; textos ganham a cor de texto
    e a fonte do kit (título = heading, demais = body); formas ciclam
    primary/accent/secondary; assinatura nome+slogan é inserida/atualizada
    como elemento ``role='brand_footer'`` (nunca duplica).
    """
    design = get_design(user, design_id)
    kit = get_brand_kit(user, kit_id)
    canvas = json.loads(json.dumps(design["canvas"]))
    colors = kit["colors"]
    canvas["background"] = {
        "color": colors["background"],
        "gradient": {"from": colors["background"], "to": colors["primary"],
                     "angle": 135},
    }
    shape_cycle = [colors["primary"], colors["accent"], colors["secondary"]]
    shape_index = 0
    for el in canvas["elements"]:
        if el.get("role") == "brand_footer":
            continue
        if el["type"] == "text":
            el["fill"] = colors["text"]
            el["font_family"] = kit["fonts"]["heading"] \
                if el["font_size"] >= 40 else kit["fonts"]["body"]
        elif el["type"] in SHAPE_TYPES:
            el["fill"] = shape_cycle[shape_index % len(shape_cycle)]
            shape_index += 1
        elif el["type"] == "line":
            el["stroke"] = colors["accent"]
    footer_text = kit["name"] + (f" — {kit['slogan']}" if kit["slogan"] else "")
    footer = next((el for el in canvas["elements"]
                   if el.get("role") == "brand_footer"), None)
    if footer is None:
        footer = {"id": uuid.uuid4().hex[:12], "type": "text",
                  "name": "Assinatura da marca", "role": "brand_footer",
                  "x": canvas["width"] * 0.06,
                  "y": canvas["height"] * 0.92,
                  "width": canvas["width"] * 0.88,
                  "height": canvas["height"] * 0.05, "rotation": 0,
                  "opacity": 0.9, "locked": False, "hidden": False,
                  "align": "center", "line_height": 1.15,
                  "font_weight": "bold"}
        canvas["elements"].append(footer)
    footer.update({"text": footer_text, "fill": colors["text"],
                   "font_family": kit["fonts"]["heading"],
                   "font_size": max(18, canvas["width"] // 36)})
    updated = update_design(user, design_id, canvas_raw=canvas)
    db.execute("UPDATE designs SET brand_kit_id = ? WHERE id = ? AND owner_id = ?",
               (kit_id, design_id, user["id"]))
    updated["brand_kit_id"] = kit_id
    return updated


# ---------------------------------------------------------------------------
# Exportação SVG (gerado do JSON)
# ---------------------------------------------------------------------------
def _hex_rgb(color: str) -> tuple[int, int, int]:
    h = color.lstrip("#")
    if len(h) == 3:
        h = "".join(c * 2 for c in h)
    return int(h[0:2], 16), int(h[2:4], 16), int(h[4:6], 16)


def _wrap_text(text: str, width_chars: int) -> list[str]:
    lines: list[str] = []
    for paragraph in (text or "").split("\n"):
        words, current = paragraph.split(), ""
        for word in words:
            candidate = f"{current} {word}".strip()
            if len(candidate) > max(4, width_chars) and current:
                lines.append(current)
                current = word
            else:
                current = candidate
        lines.append(current)
    return lines or [""]


def _text_lines(el: dict) -> list[str]:
    # Estimativa de largura média de glifo ~0.55em (wrap p/ SVG/PNG/PDF).
    chars = max(4, int(el["width"] / max(1.0, el["font_size"] * 0.55)))
    return _wrap_text(el["text"], chars)


def _transform(el: dict) -> str:
    if not el.get("rotation"):
        return ""
    cx, cy = el["x"] + el["width"] / 2, el["y"] + el["height"] / 2
    return f' transform="rotate({el["rotation"]:.2f} {cx:.1f} {cy:.1f})"'


def render_svg(canvas: dict) -> str:
    w, h = canvas["width"], canvas["height"]
    bg = canvas["background"]
    defs, parts = [], []
    if bg.get("gradient"):
        g = bg["gradient"]
        rad = math.radians(g["angle"] - 90)
        x2, y2 = 0.5 + math.cos(rad) / 2, 0.5 + math.sin(rad) / 2
        defs.append(
            f'<linearGradient id="bg" x1="{1 - x2:.3f}" y1="{1 - y2:.3f}"'
            f' x2="{x2:.3f}" y2="{y2:.3f}">'
            f'<stop offset="0" stop-color="{g["from"]}"/>'
            f'<stop offset="1" stop-color="{g["to"]}"/></linearGradient>')
        parts.append(f'<rect width="{w}" height="{h}" fill="url(#bg)"/>')
    else:
        parts.append(f'<rect width="{w}" height="{h}" fill="{bg["color"]}"/>')
    if bg.get("image"):
        parts.append(
            f'<image href="{xml_escape(bg["image"], {chr(34): "&quot;"})}"'
            f' width="{w}" height="{h}" preserveAspectRatio="xMidYMid slice"/>')
    for el in canvas["elements"]:
        if el.get("hidden"):
            continue
        opacity = f' opacity="{el["opacity"]:.3f}"' if el["opacity"] < 1 else ""
        common = f"{opacity}{_transform(el)}"
        stroke = (f' stroke="{el["stroke"]}" stroke-width="{el["stroke_width"]:.1f}"'
                  if el.get("stroke") and el.get("stroke_width") else "")
        if el["type"] == "rect":
            parts.append(
                f'<rect x="{el["x"]:.1f}" y="{el["y"]:.1f}"'
                f' width="{el["width"]:.1f}" height="{el["height"]:.1f}"'
                f' rx="{el["corner_radius"]:.1f}" fill="{el["fill"]}"{stroke}{common}/>')
        elif el["type"] == "circle":
            parts.append(
                f'<ellipse cx="{el["x"] + el["width"] / 2:.1f}"'
                f' cy="{el["y"] + el["height"] / 2:.1f}"'
                f' rx="{el["width"] / 2:.1f}" ry="{el["height"] / 2:.1f}"'
                f' fill="{el["fill"]}"{stroke}{common}/>')
        elif el["type"] == "triangle":
            points = (f'{el["x"] + el["width"] / 2:.1f},{el["y"]:.1f} '
                      f'{el["x"]:.1f},{el["y"] + el["height"]:.1f} '
                      f'{el["x"] + el["width"]:.1f},{el["y"] + el["height"]:.1f}')
            parts.append(f'<polygon points="{points}" fill="{el["fill"]}"{stroke}{common}/>')
        elif el["type"] == "line":
            parts.append(
                f'<line x1="{el["x"]:.1f}" y1="{el["y"]:.1f}"'
                f' x2="{el["x"] + el["width"]:.1f}" y2="{el["y"] + el["height"]:.1f}"'
                f' stroke="{el["stroke"] or el["fill"]}"'
                f' stroke-width="{max(1.0, el["stroke_width"]):.1f}"{common}/>')
        elif el["type"] == "image":
            parts.append(
                f'<image href="{xml_escape(el["src"], {chr(34): "&quot;"})}"'
                f' x="{el["x"]:.1f}" y="{el["y"]:.1f}" width="{el["width"]:.1f}"'
                f' height="{el["height"]:.1f}"'
                f' preserveAspectRatio="xMidYMid slice"{common}/>')
        elif el["type"] == "text":
            anchor = {"left": "start", "center": "middle", "right": "end"}[el["align"]]
            tx = {"left": el["x"], "center": el["x"] + el["width"] / 2,
                  "right": el["x"] + el["width"]}[el["align"]]
            weight = ' font-weight="bold"' if el["font_weight"] == "bold" else ""
            tspans = "".join(
                f'<tspan x="{tx:.1f}" dy="{0 if i == 0 else el["font_size"] * el["line_height"]:.1f}">'
                f'{xml_escape(line) or " "}</tspan>'
                for i, line in enumerate(_text_lines(el)))
            parts.append(
                f'<text x="{tx:.1f}" y="{el["y"] + el["font_size"]:.1f}"'
                f' font-family="{xml_escape(el["font_family"], {chr(34): "&quot;"})}, sans-serif"'
                f' font-size="{el["font_size"]:.1f}" fill="{el["fill"]}"'
                f' text-anchor="{anchor}"{weight}{common}>{tspans}</text>')
    defs_xml = f"<defs>{''.join(defs)}</defs>" if defs else ""
    return (f'<svg xmlns="http://www.w3.org/2000/svg" width="{w}" height="{h}"'
            f' viewBox="0 0 {w} {h}">{defs_xml}{"".join(parts)}</svg>')


# ---------------------------------------------------------------------------
# Exportação raster (Pillow, opcional) — PNG/JPG/WEBP
# ---------------------------------------------------------------------------
def _pillow():
    try:
        from PIL import Image, ImageDraw, ImageFont  # noqa: F401
        return Image, ImageDraw, ImageFont
    except Exception:
        return None


_FONT_CANDIDATES = {
    "bold": [
        "/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf",
        "/usr/share/fonts/truetype/noto/NotoSans-Bold.ttf",
        "C:/Windows/Fonts/arialbd.ttf", "C:/Windows/Fonts/segoeuib.ttf",
    ],
    "normal": [
        "/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf",
        "/usr/share/fonts/truetype/noto/NotoSans-Regular.ttf",
        "C:/Windows/Fonts/arial.ttf", "C:/Windows/Fonts/segoeui.ttf",
    ],
}


def _font(ImageFont, size: int, bold: bool):
    for path in _FONT_CANDIDATES["bold" if bold else "normal"]:
        if Path(path).is_file():
            try:
                return ImageFont.truetype(path, size)
            except Exception:
                continue
    try:
        return ImageFont.load_default(size=size)
    except TypeError:
        return ImageFont.load_default()


def _gradient_image(Image, w: int, h: int, color_from: str, color_to: str,
                    angle: float):
    strip = Image.linear_gradient("L").resize((max(w, h) * 2, 1))
    strip = strip.resize((max(w, h) * 2, max(w, h) * 2))
    base = Image.new("RGB", strip.size, _hex_rgb(color_from))
    top = Image.new("RGB", strip.size, _hex_rgb(color_to))
    blended = Image.composite(top, base, strip)
    rotated = blended.rotate(-angle + 90, resample=Image.BILINEAR)
    cx, cy = rotated.size[0] // 2, rotated.size[1] // 2
    return rotated.crop((cx - w // 2, cy - h // 2, cx + (w - w // 2),
                         cy + (h - h // 2)))


def _decode_data_image(src: str):
    match = _DATA_IMG_RE.match(src or "")
    if not match or match.group(1) == "svg+xml":
        return None
    try:
        return base64.b64decode(match.group(2), validate=True)
    except Exception:
        return None


def render_raster(canvas: dict, fmt: str = "png", scale: float = 1.0) -> bytes:
    pillow = _pillow()
    if pillow is None:
        raise PngUnavailable(
            "Renderização PNG/JPG/WEBP indisponível neste servidor "
            "(Pillow não instalado). Exporte em SVG ou PDF.")
    Image, ImageDraw, ImageFont = pillow
    scale = max(0.1, min(3.0, scale))
    w, h = int(canvas["width"] * scale), int(canvas["height"] * scale)
    bg = canvas["background"]
    if bg.get("gradient"):
        g = bg["gradient"]
        img = _gradient_image(Image, w, h, g["from"], g["to"], g["angle"])
    else:
        img = Image.new("RGB", (w, h), _hex_rgb(bg["color"]))
    img = img.convert("RGBA")
    if bg.get("image"):
        raw = _decode_data_image(bg["image"])
        if raw:
            try:
                layer = Image.open(io.BytesIO(raw)).convert("RGBA")
                layer = layer.resize((w, h))
                img.alpha_composite(layer)
            except Exception:
                pass
    for el in canvas["elements"]:
        if el.get("hidden"):
            continue
        ew, eh = max(1, int(el["width"] * scale)), max(1, int(el["height"] * scale))
        layer = Image.new("RGBA", (ew, eh), (0, 0, 0, 0))
        draw = ImageDraw.Draw(layer)
        alpha = int(255 * el["opacity"])
        fill = _hex_rgb(el["fill"]) + (alpha,) if el.get("fill") else None
        stroke = _hex_rgb(el["stroke"]) + (alpha,) if el.get("stroke") else None
        sw = max(1, int(el.get("stroke_width", 0) * scale)) \
            if el.get("stroke_width") else 1
        if el["type"] == "rect":
            draw.rounded_rectangle(
                [0, 0, ew - 1, eh - 1],
                radius=int(el["corner_radius"] * scale), fill=fill,
                outline=stroke if el.get("stroke_width") else None, width=sw)
        elif el["type"] == "circle":
            draw.ellipse([0, 0, ew - 1, eh - 1], fill=fill,
                         outline=stroke if el.get("stroke_width") else None,
                         width=sw)
        elif el["type"] == "triangle":
            draw.polygon([(ew // 2, 0), (0, eh - 1), (ew - 1, eh - 1)],
                         fill=fill)
        elif el["type"] == "line":
            draw.line([0, 0, ew - 1, eh - 1], fill=stroke or fill, width=sw)
        elif el["type"] == "image":
            raw = _decode_data_image(el["src"])
            pasted = False
            if raw:
                try:
                    pic = Image.open(io.BytesIO(raw)).convert("RGBA")
                    pic = pic.resize((ew, eh))
                    if alpha < 255:
                        pic.putalpha(pic.getchannel("A").point(
                            lambda a: a * alpha // 255))
                    layer.alpha_composite(pic)
                    pasted = True
                except Exception:
                    pasted = False
            if not pasted:
                # URL externa não é baixada (anti-SSRF): marcador honesto.
                draw.rectangle([0, 0, ew - 1, eh - 1], fill=(30, 34, 50, alpha),
                               outline=(131, 102, 255, alpha), width=2)
                draw.text((8, 8), "imagem externa",
                          font=_font(ImageFont, max(12, int(16 * scale)), False),
                          fill=(244, 246, 252, alpha))
        elif el["type"] == "text":
            font = _font(ImageFont, max(6, int(el["font_size"] * scale)),
                         el["font_weight"] == "bold")
            line_h = el["font_size"] * el["line_height"] * scale
            for i, line in enumerate(_text_lines(el)):
                bbox = draw.textbbox((0, 0), line or " ", font=font)
                tw = bbox[2] - bbox[0]
                tx = {"left": 0, "center": (ew - tw) // 2,
                      "right": ew - tw}[el["align"]]
                draw.text((tx, int(i * line_h)), line, font=font, fill=fill)
        if el.get("rotation"):
            layer = layer.rotate(-el["rotation"], expand=True,
                                 resample=Image.BICUBIC)
            ox = int(el["x"] * scale) - (layer.size[0] - ew) // 2
            oy = int(el["y"] * scale) - (layer.size[1] - eh) // 2
        else:
            ox, oy = int(el["x"] * scale), int(el["y"] * scale)
        img.alpha_composite(layer, (ox, oy))
    out = io.BytesIO()
    if fmt == "png":
        img.save(out, "PNG")
    elif fmt in ("jpg", "jpeg"):
        img.convert("RGB").save(out, "JPEG", quality=92)
    elif fmt == "webp":
        img.save(out, "WEBP", quality=92)
    else:
        raise ValueError(f"Formato raster não suportado: {fmt}.")
    return out.getvalue()


# ---------------------------------------------------------------------------
# Exportação PDF (gerador próprio, stdlib)
# ---------------------------------------------------------------------------
def _pdf_text(text: str) -> bytes:
    raw = (text or "").encode("latin-1", "replace")
    return b"(" + raw.replace(b"\\", b"\\\\").replace(b"(", b"\\(") \
        .replace(b")", b"\\)") + b")"


def _pdf_color(color: str) -> str:
    r, g, b = _hex_rgb(color)
    return f"{r / 255:.3f} {g / 255:.3f} {b / 255:.3f}"


def render_pdf(canvas: dict) -> bytes:
    """PDF de uma página no tamanho do canvas (1 unidade = 1 pt).

    Formas, gradiente axial, texto (Helvetica/Helvetica-Bold, latin-1) e
    imagens raster embutidas (decodificadas com Pillow quando presente;
    sem Pillow ou imagem externa, a imagem é omitida — nunca inventada).
    Rotação de elemento é aplicada via matriz de transformação.
    """
    w, h = canvas["width"], canvas["height"]
    bg = canvas["background"]
    objects: list[bytes] = []
    image_objects: dict[int, str] = {}  # índice do elemento -> nome /ImN

    def add_object(body: bytes) -> int:
        objects.append(body)
        return len(objects)  # número do objeto (1-based)

    # Objetos reservados: 1 catálogo, 2 páginas, 3 página, 4 conteúdo,
    # 5 fonte normal, 6 fonte bold; demais conforme necessidade.
    for _ in range(6):
        objects.append(b"")
    shading_name = None
    if bg.get("gradient"):
        g = bg["gradient"]
        rad = math.radians(g["angle"] - 90)
        cx, cy = w / 2, h / 2
        dx, dy = math.cos(rad) * max(w, h) / 2, -math.sin(rad) * max(w, h) / 2
        num = add_object(
            (f"<< /ShadingType 2 /ColorSpace /DeviceRGB"
             f" /Coords [{cx - dx:.1f} {cy - dy:.1f} {cx + dx:.1f} {cy + dy:.1f}]"
             f" /Function << /FunctionType 2 /Domain [0 1]"
             f" /C0 [{_pdf_color(g['from'])}] /C1 [{_pdf_color(g['to'])}] /N 1 >>"
             f" /Extend [true true] >>").encode())
        shading_name = ("/Sh1", num)

    pillow = _pillow()
    for idx, el in enumerate(canvas["elements"]):
        if el["type"] != "image" or el.get("hidden") or pillow is None:
            continue
        raw = _decode_data_image(el["src"])
        if not raw:
            continue
        Image = pillow[0]
        try:
            pic = Image.open(io.BytesIO(raw)).convert("RGB")
        except Exception:
            continue
        data = zlib.compress(pic.tobytes())
        num = add_object(
            f"<< /Type /XObject /Subtype /Image /Width {pic.size[0]}"
            f" /Height {pic.size[1]} /ColorSpace /DeviceRGB"
            f" /BitsPerComponent 8 /Filter /FlateDecode"
            f" /Length {len(data)} >>\nstream\n".encode()
            + data + b"\nendstream")
        image_objects[idx] = (f"/Im{idx}", num)

    ops: list[str] = []

    def y_top(y: float, height: float = 0) -> float:
        return h - y - height

    if shading_name:
        ops.append(f"q 0 0 {w} {h} re W n {shading_name[0]} sh Q")
    else:
        ops.append(f"{_pdf_color(bg['color'])} rg 0 0 {w} {h} re f")

    for idx, el in enumerate(canvas["elements"]):
        if el.get("hidden"):
            continue
        ops.append("q")
        if el.get("rotation"):
            rad = math.radians(-el["rotation"])
            cx, cy = el["x"] + el["width"] / 2, h - (el["y"] + el["height"] / 2)
            cosr, sinr = math.cos(rad), math.sin(rad)
            ops.append(
                f"{cosr:.4f} {sinr:.4f} {-sinr:.4f} {cosr:.4f} "
                f"{cx - cosr * cx + sinr * cy:.2f} "
                f"{cy - sinr * cx - cosr * cy:.2f} cm")
        x, y = el["x"], y_top(el["y"], el["height"])
        ew, eh = el["width"], el["height"]
        if el["type"] in SHAPE_TYPES or el["type"] == "line":
            if el.get("fill"):
                ops.append(f"{_pdf_color(el['fill'])} rg")
            if el.get("stroke"):
                ops.append(f"{_pdf_color(el['stroke'])} RG "
                           f"{max(0.5, el.get('stroke_width') or 1):.1f} w")
            paint = "B" if el.get("stroke") and el.get("stroke_width") \
                and el["type"] != "line" else "f"
            if el["type"] == "rect":
                r = min(el["corner_radius"], ew / 2, eh / 2)
                if r > 0:
                    k = 0.5523 * r
                    ops.append(
                        f"{x + r:.1f} {y:.1f} m {x + ew - r:.1f} {y:.1f} l "
                        f"{x + ew - r + k:.1f} {y:.1f} {x + ew:.1f} {y + r - k:.1f} "
                        f"{x + ew:.1f} {y + r:.1f} c {x + ew:.1f} {y + eh - r:.1f} l "
                        f"{x + ew:.1f} {y + eh - r + k:.1f} {x + ew - r + k:.1f} "
                        f"{y + eh:.1f} {x + ew - r:.1f} {y + eh:.1f} c "
                        f"{x + r:.1f} {y + eh:.1f} l {x + r - k:.1f} {y + eh:.1f} "
                        f"{x:.1f} {y + eh - r + k:.1f} {x:.1f} {y + eh - r:.1f} c "
                        f"{x:.1f} {y + r:.1f} l {x:.1f} {y + r - k:.1f} "
                        f"{x + r - k:.1f} {y:.1f} {x + r:.1f} {y:.1f} c h {paint}")
                else:
                    ops.append(f"{x:.1f} {y:.1f} {ew:.1f} {eh:.1f} re {paint}")
            elif el["type"] == "circle":
                rx, ry, cx, cy = ew / 2, eh / 2, x + ew / 2, y + eh / 2
                kx, ky = 0.5523 * rx, 0.5523 * ry
                ops.append(
                    f"{cx + rx:.1f} {cy:.1f} m {cx + rx:.1f} {cy + ky:.1f} "
                    f"{cx + kx:.1f} {cy + ry:.1f} {cx:.1f} {cy + ry:.1f} c "
                    f"{cx - kx:.1f} {cy + ry:.1f} {cx - rx:.1f} {cy + ky:.1f} "
                    f"{cx - rx:.1f} {cy:.1f} c {cx - rx:.1f} {cy - ky:.1f} "
                    f"{cx - kx:.1f} {cy - ry:.1f} {cx:.1f} {cy - ry:.1f} c "
                    f"{cx + kx:.1f} {cy - ry:.1f} {cx + rx:.1f} {cy - ky:.1f} "
                    f"{cx + rx:.1f} {cy:.1f} c h {paint}")
            elif el["type"] == "triangle":
                ops.append(
                    f"{x + ew / 2:.1f} {y + eh:.1f} m {x:.1f} {y:.1f} l "
                    f"{x + ew:.1f} {y:.1f} l h {paint}")
            else:  # line
                ops.append(f"{x:.1f} {y + eh:.1f} m {x + ew:.1f} {y:.1f} l S")
        elif el["type"] == "image":
            if idx in image_objects:
                ops.append(f"q {ew:.1f} 0 0 {eh:.1f} {x:.1f} {y:.1f} cm "
                           f"{image_objects[idx][0]} Do Q")
        elif el["type"] == "text":
            font = "/F2" if el["font_weight"] == "bold" else "/F1"
            size = el["font_size"]
            ops.append(f"{_pdf_color(el['fill'])} rg BT {font} {size:.1f} Tf")
            for i, line in enumerate(_text_lines(el)):
                # Largura estimada Helvetica ~0.55em (alinhamento aprox.).
                tw = len(line) * size * 0.55
                tx = {"left": x, "center": x + (ew - tw) / 2,
                      "right": x + ew - tw}[el["align"]]
                ty = h - el["y"] - size - i * size * el["line_height"]
                ops.append(f"1 0 0 1 {tx:.1f} {ty:.1f} Tm ")
                ops.append(_pdf_text(line).decode("latin-1") + " Tj")
            ops.append("ET")
        ops.append("Q")

    content = "\n".join(ops).encode("latin-1", "replace")
    resources = "<< /Font << /F1 5 0 R /F2 6 0 R >>"
    if shading_name:
        resources += f" /Shading << {shading_name[0]} {shading_name[1]} 0 R >>"
    if image_objects:
        resources += " /XObject << " + " ".join(
            f"{name} {num} 0 R" for name, num in image_objects.values()) + " >>"
    resources += " >>"
    objects[0] = b"<< /Type /Catalog /Pages 2 0 R >>"
    objects[1] = b"<< /Type /Pages /Kids [3 0 R] /Count 1 >>"
    objects[2] = (f"<< /Type /Page /Parent 2 0 R /MediaBox [0 0 {w} {h}]"
                  f" /Resources {resources} /Contents 4 0 R >>").encode()
    objects[3] = (f"<< /Length {len(content)} >>\nstream\n".encode()
                  + content + b"\nendstream")
    objects[4] = b"<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica"
    objects[4] += b" /Encoding /WinAnsiEncoding >>"
    objects[5] = (b"<< /Type /Font /Subtype /Type1"
                  b" /BaseFont /Helvetica-Bold /Encoding /WinAnsiEncoding >>")

    out = bytearray(b"%PDF-1.4\n")
    offsets = []
    for i, body in enumerate(objects, start=1):
        offsets.append(len(out))
        out += f"{i} 0 obj\n".encode() + body + b"\nendobj\n"
    xref = len(out)
    out += f"xref\n0 {len(objects) + 1}\n".encode()
    out += b"0000000000 65535 f \n"
    for offset in offsets:
        out += f"{offset:010d} 00000 n \n".encode()
    out += (f"trailer\n<< /Size {len(objects) + 1} /Root 1 0 R >>\n"
            f"startxref\n{xref}\n%%EOF\n").encode()
    return bytes(out)


EXPORT_FORMATS = {
    "svg": ("image/svg+xml", "svg"),
    "png": ("image/png", "png"),
    "jpg": ("image/jpeg", "jpg"),
    "webp": ("image/webp", "webp"),
    "pdf": ("application/pdf", "pdf"),
}


def export_design(canvas: dict, fmt: str, scale: float = 1.0) -> tuple[bytes, str, str]:
    fmt = (fmt or "png").lower()
    if fmt not in EXPORT_FORMATS:
        raise ValueError(
            f"Formato de exportação não suportado: {fmt}. "
            f"Use: {', '.join(EXPORT_FORMATS)}.")
    media_type, extension = EXPORT_FORMATS[fmt]
    if fmt == "svg":
        return render_svg(canvas).encode("utf-8"), media_type, extension
    if fmt == "pdf":
        return render_pdf(canvas), media_type, extension
    return render_raster(canvas, fmt, scale), media_type, extension


# ---------------------------------------------------------------------------
# Design Intelligence: verificação de qualidade (seção 47)
# ---------------------------------------------------------------------------
def _luminance(color: str) -> float:
    def channel(v: int) -> float:
        s = v / 255
        return s / 12.92 if s <= 0.03928 else ((s + 0.055) / 1.055) ** 2.4
    r, g, b = _hex_rgb(color)
    return 0.2126 * channel(r) + 0.7152 * channel(g) + 0.0722 * channel(b)


def contrast_ratio(color_a: str, color_b: str) -> float:
    la, lb = _luminance(color_a), _luminance(color_b)
    hi, lo = max(la, lb), min(la, lb)
    return (hi + 0.05) / (lo + 0.05)


def quality_report(canvas: dict) -> dict:
    """Checagens reais: contraste WCAG, overflow, legibilidade, sobreposição."""
    issues: list[dict] = []
    bg = canvas["background"]
    bg_colors = [bg["gradient"]["from"], bg["gradient"]["to"]] \
        if bg.get("gradient") else [bg["color"]]
    w, h = canvas["width"], canvas["height"]
    texts = []
    for el in canvas["elements"]:
        if el.get("hidden"):
            continue
        if el["x"] < 0 or el["y"] < 0 or el["x"] + el["width"] > w \
                or el["y"] + el["height"] > h:
            issues.append({"element_id": el["id"], "kind": "overflow",
                           "message": f"'{el['name']}' passa da borda do canvas."})
        if el["type"] == "text":
            texts.append(el)
            ratio = min(contrast_ratio(el["fill"], c) for c in bg_colors)
            minimum = 3.0 if el["font_size"] >= 24 else 4.5
            if ratio < minimum:
                issues.append({
                    "element_id": el["id"], "kind": "contrast",
                    "message": (f"Contraste de '{el['name']}' é {ratio:.1f}:1 "
                                f"(mínimo WCAG {minimum}:1).")})
            if el["font_size"] < 14:
                issues.append({
                    "element_id": el["id"], "kind": "readability",
                    "message": f"Fonte de '{el['name']}' abaixo de 14px."})
            if not el["text"].strip():
                issues.append({"element_id": el["id"], "kind": "empty_text",
                               "message": f"'{el['name']}' está sem texto."})
    for i, a in enumerate(texts):
        for b in texts[i + 1:]:
            overlap_x = min(a["x"] + a["width"], b["x"] + b["width"]) \
                - max(a["x"], b["x"])
            overlap_y = min(a["y"] + a["height"], b["y"] + b["height"]) \
                - max(a["y"], b["y"])
            if overlap_x > 10 and overlap_y > 10:
                issues.append({
                    "element_id": a["id"], "kind": "overlap",
                    "message": f"Textos '{a['name']}' e '{b['name']}' se sobrepõem."})
    if not canvas["elements"]:
        issues.append({"element_id": None, "kind": "empty",
                       "message": "Design sem elementos."})
    return {"ok": not issues, "issues": issues,
            "elements": len(canvas["elements"])}


# ---------------------------------------------------------------------------
# Cartaz por prompt via IA existente (texto/layout -> design editável)
# ---------------------------------------------------------------------------
_POSTER_SYSTEM = (
    "Você é a Pandora Astra, diretora de design. Responda SOMENTE com um "
    "objeto JSON válido, sem markdown, neste formato: "
    '{"title": "título curto e forte", "subtitle": "subtítulo de uma frase", '
    '"bullets": ["até 4 tópicos curtos"], "cta": "chamada para ação curta"}. '
    "Escreva em português brasileiro, no tom pedido. Não invente preços, "
    "telefones nem endereços que não estejam no pedido."
)


def _parse_poster_json(text: str) -> dict:
    cleaned = (text or "").strip()
    cleaned = re.sub(r"^```(?:json)?\s*|\s*```$", "", cleaned)
    start, end = cleaned.find("{"), cleaned.rfind("}")
    if start >= 0 and end > start:
        try:
            data = json.loads(cleaned[start:end + 1])
            if isinstance(data, dict) and str(data.get("title") or "").strip():
                bullets = data.get("bullets") or []
                return {
                    "title": str(data["title"]).strip()[:160],
                    "subtitle": str(data.get("subtitle") or "").strip()[:300],
                    "bullets": [str(b).strip()[:120] for b in bullets[:4]
                                if str(b).strip()],
                    "cta": str(data.get("cta") or "").strip()[:80],
                }
        except ValueError:
            pass
    # IA respondeu texto livre: usa as linhas reais dela (nada inventado).
    lines = [ln.strip(" -*#") for ln in cleaned.splitlines() if ln.strip()]
    if not lines:
        raise DesignAIUnavailable(
            "A IA respondeu vazio; tente reformular o pedido.")
    return {"title": lines[0][:160],
            "subtitle": lines[1][:300] if len(lines) > 1 else "",
            "bullets": [ln[:120] for ln in lines[2:6]], "cta": ""}


def build_poster_canvas(content: dict, fmt: str, direction: str,
                        kit: dict | None = None) -> dict:
    """Layout determinístico e editável a partir do conteúdo da IA."""
    spec = FORMATS.get(fmt, FORMATS[DEFAULT_FORMAT])
    w, h = spec["width"], spec["height"]
    if kit:
        bg_from = kit["colors"]["background"]
        bg_to = kit["colors"]["primary"]
        accent, text_color = kit["colors"]["accent"], kit["colors"]["text"]
        heading_font = kit["fonts"]["heading"]
        body_font = kit["fonts"]["body"]
    else:
        bg_from, accent, text_color = _DIRECTION_PALETTES.get(
            direction, _DIRECTION_PALETTES["CUSTOM"])
        bg_to = accent if direction not in ("MINIMAL", "EDITORIAL",
                                            "ELEGANT", "PLAYFUL",
                                            "BRUTALIST", "LIGHT_PROFESSIONAL") \
            else bg_from
        heading_font, body_font = "Space Grotesk", "Inter"
    margin = w * 0.08
    elements: list[dict] = [
        {"type": "circle", "name": "Círculo decorativo",
         "x": w * 0.62, "y": h * 0.03, "width": w * 0.34,
         "height": w * 0.34, "fill": accent, "opacity": 0.25},
        {"type": "rect", "name": "Barra de destaque", "x": margin,
         "y": h * 0.10, "width": w * 0.14, "height": max(8, h * 0.012),
         "fill": accent, "corner_radius": 8},
        {"type": "text", "name": "Título", "text": content["title"],
         "x": margin, "y": h * 0.15, "width": w - 2 * margin,
         "height": h * 0.26, "font_family": heading_font,
         "font_size": max(36, w // 13), "font_weight": "bold",
         "fill": text_color, "align": "left", "line_height": 1.08},
    ]
    cursor = 0.44
    if content["subtitle"]:
        elements.append({
            "type": "text", "name": "Subtítulo", "text": content["subtitle"],
            "x": margin, "y": h * cursor, "width": w - 2 * margin,
            "height": h * 0.12, "font_family": body_font,
            "font_size": max(22, w // 30), "fill": text_color,
            "opacity": 0.92, "align": "left", "line_height": 1.25})
        cursor += 0.15
    for bullet in content["bullets"]:
        elements.append({
            "type": "text", "name": "Tópico", "text": f"•  {bullet}",
            "x": margin, "y": h * cursor, "width": w - 2 * margin,
            "height": h * 0.06, "font_family": body_font,
            "font_size": max(20, w // 34), "fill": text_color,
            "align": "left", "line_height": 1.2})
        cursor += 0.075
    if content["cta"]:
        cta_w = min(w - 2 * margin, max(w * 0.34, len(content["cta"]) * w * 0.016))
        elements.append({
            "type": "rect", "name": "Botão CTA", "x": margin, "y": h * 0.82,
            "width": cta_w, "height": h * 0.065, "fill": accent,
            "corner_radius": h * 0.032})
        elements.append({
            "type": "text", "name": "Texto CTA", "text": content["cta"],
            "x": margin, "y": h * 0.832, "width": cta_w, "height": h * 0.05,
            "font_family": heading_font, "font_size": max(20, w // 36),
            "font_weight": "bold", "fill": "#FFFFFF", "align": "center"})
    return normalize_canvas({
        "width": w, "height": h,
        "background": {"color": bg_from,
                       "gradient": {"from": bg_from, "to": bg_to, "angle": 135}},
        "elements": elements,
    }, fmt)


async def generate_poster(settings: Settings, user, workspace_id: int,
                          prompt: str, fmt: str = DEFAULT_FORMAT,
                          name: str | None = None,
                          brand_kit_id: int | None = None,
                          direction: str = "CUSTOM") -> dict:
    """Gera cartaz editável: IA escreve título/subtítulo/tópicos/CTA.

    Consome 1 mensagem da cota diária de IA do plano (registrada só após
    sucesso, com usage real quando o provedor informa). Sem IA
    configurada: DesignAIUnavailable, nenhum design criado, cota intacta.
    """
    prompt = (prompt or "").strip()
    if len(prompt) < 3:
        raise ValueError("Descreva o cartaz que você quer (mínimo 3 caracteres).")
    if len(prompt) > 2000:
        raise ValueError("Pedido acima de 2000 caracteres.")
    fmt = fmt if fmt in FORMATS else DEFAULT_FORMAT
    direction = direction if direction in DIRECTIONS else "CUSTOM"
    kit = get_brand_kit(user, brand_kit_id) if brand_kit_id else None
    try:
        check_ai_quota(settings, user)
    except QuotaExceeded as exc:
        raise DesignQuotaExceeded(exc.message) from exc
    tone_hint = f" Tom da marca: {kit['tone']}." if kit and kit["tone"] else ""
    brand_hint = (f" Marca: {kit['name']}"
                  + (f" ({kit['slogan']})" if kit["slogan"] else "") + "."
                  ) if kit else ""
    history = [
        {"role": "system", "content": _POSTER_SYSTEM},
        {"role": "user", "content":
            f"Direção visual: {direction}. Formato: {FORMATS[fmt]['name']}. "
            f"Pedido: {prompt}{brand_hint}{tone_hint}"},
    ]
    try:
        text, usage = await ai_service.complete_chat(settings, history)
    except ai_service.ProviderNotConfigured as exc:
        raise DesignAIUnavailable(
            "IA não configurada neste servidor; o cartaz por prompt "
            "depende dela. Você pode criar o design manualmente no editor."
        ) from exc
    except ai_service.ProviderError as exc:
        raise DesignAIUnavailable(f"Falha no provedor de IA: {exc}") from exc
    content = _parse_poster_json(text)
    canvas = build_poster_canvas(content, fmt, direction, kit)
    design = create_design(
        user, workspace_id, name or content["title"][:80], fmt, canvas,
        source="ai_poster", brand_kit_id=brand_kit_id)
    if kit:
        design = apply_brand_kit(user, design["id"], kit["id"])
    record_usage(user["id"], workspace_id, "ai_message", 1,
                 {"kind": "design_poster", "design_id": design["id"],
                  "format": fmt, "direction": direction})
    record_usage(user["id"], workspace_id, "ai_usage", 0,
                 {"usage": usage, "kind": "design_poster"})
    record_usage(user["id"], workspace_id, "design_generation", 1,
                 {"design_id": design["id"], "format": fmt})
    return design
