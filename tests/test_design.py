"""Pandora Canvas + Brand Kit (seções 15, 47 e 48).

CRUD isolado por dono, formatos sociais, exportação real SVG/PNG/JPG/
WEBP/PDF gerada do JSON, brand kit aplicável, qualidade (contraste/
overflow) e cartaz por IA com DUBLÊ ROTULADO de ``complete_chat``
(provedor externo Azure) + falha honesta 503 sem IA configurada.
"""
import base64
import io
import json
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from app import db
from app.main import create_app
from app.routers import design as design_router
from app.services import ai as ai_service
from app.services import design as design_service
from tests.conftest import make_settings, register

PNG_1PX = ("data:image/png;base64,"
           "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mP8"
           "Xw8AAwMCAO+ip1sAAAAASUVORK5CYII=")


@pytest.fixture()
def design_client(tmp_path):
    app = create_app(make_settings(tmp_path))
    app.include_router(design_router.router)
    with TestClient(app) as client:
        register(client)
        yield client


def _canvas(**overrides):
    canvas = {
        "width": 1080, "height": 1080,
        "background": {"gradient": {"from": "#0E111B", "to": "#8366FF",
                                    "angle": 135}},
        "elements": [
            {"type": "rect", "name": "Caixa", "x": 80, "y": 80,
             "width": 400, "height": 200, "fill": "#32D5FF",
             "corner_radius": 24},
            {"type": "circle", "name": "Bola", "x": 700, "y": 100,
             "width": 200, "height": 200, "fill": "#FF647C"},
            {"type": "text", "name": "Título", "text": "Promoção <imperdível> & cia",
             "x": 80, "y": 420, "width": 920, "height": 220,
             "font_size": 84, "font_weight": "bold", "fill": "#FFFFFF",
             "align": "center"},
            {"type": "image", "name": "Foto", "x": 80, "y": 700,
             "width": 300, "height": 300, "src": PNG_1PX},
            {"type": "line", "name": "Risca", "x": 80, "y": 380,
             "width": 920, "height": 0, "stroke": "#32D6A0",
             "stroke_width": 6},
        ],
    }
    canvas.update(overrides)
    return canvas


def _create(client, name="Cartaz teste", canvas=None, fmt="post_quadrado"):
    resp = client.post("/api/v1/design/designs", json={
        "name": name, "format": fmt, "canvas": canvas or _canvas()})
    assert resp.status_code == 201, resp.text
    return resp.json()


def test_crud_formatos_e_isolamento(design_client, tmp_path):
    cat = design_client.get("/api/v1/design/formats").json()
    ids = {f["id"]: f for f in cat["formats"]}
    assert ids["story"]["width"] == 1080 and ids["story"]["height"] == 1920
    assert ids["post_quadrado"]["width"] == 1080
    assert "DARK_PROFESSIONAL" in cat["directions"]

    design = _create(design_client)
    assert design["canvas"]["elements"][2]["text"].startswith("Promoção")
    assert design["size_bytes"] > 0

    # Novo design sem canvas nasce com template editável no formato pedido.
    blank = design_client.post("/api/v1/design/designs", json={
        "name": "Story novo", "format": "story"}).json()
    assert blank["canvas"]["height"] == 1920
    assert blank["canvas"]["elements"]

    updated = design_client.put(f"/api/v1/design/designs/{design['id']}",
                                json={"name": "Renomeado"}).json()
    assert updated["name"] == "Renomeado"
    copy = design_client.post(
        f"/api/v1/design/designs/{design['id']}/duplicate").json()
    assert copy["name"].endswith("(cópia)") and copy["id"] != design["id"]
    assert len(design_client.get("/api/v1/design/designs").json()["designs"]) == 3

    assert design_client.delete(
        f"/api/v1/design/designs/{copy['id']}").status_code == 200
    assert design_client.get(
        f"/api/v1/design/designs/{copy['id']}").status_code == 404

    # Isolamento no MESMO banco: segunda conta não vê nem apaga (404).
    design_client.post("/api/v1/auth/logout")
    register(design_client, email="outra@exemplo.com", name="Outra")
    assert design_client.get(
        f"/api/v1/design/designs/{design['id']}").status_code == 404
    assert design_client.delete(
        f"/api/v1/design/designs/{design['id']}").status_code == 404
    assert design_client.get("/api/v1/design/designs").json()["designs"] == []


def test_validacao_canvas(design_client):
    bad_type = _canvas(elements=[{"type": "video", "x": 0, "y": 0,
                                  "width": 10, "height": 10}])
    resp = design_client.post("/api/v1/design/designs", json={
        "name": "Ruim", "canvas": bad_type})
    assert resp.status_code == 422
    bad_src = _canvas(elements=[{"type": "image", "x": 0, "y": 0,
                                 "width": 10, "height": 10,
                                 "src": "javascript:alert(1)"}])
    resp = design_client.post("/api/v1/design/designs", json={
        "name": "Ruim 2", "canvas": bad_src})
    assert resp.status_code == 422
    many = _canvas(elements=[{"type": "rect", "x": 0, "y": 0, "width": 5,
                              "height": 5}] * 201)
    resp = design_client.post("/api/v1/design/designs", json={
        "name": "Muitos", "canvas": many})
    assert resp.status_code == 422


def test_export_svg_png_jpg_webp_pdf(design_client):
    design = _create(design_client)
    svg = design_client.get(
        f"/api/v1/design/designs/{design['id']}/export?format=svg")
    assert svg.status_code == 200
    assert svg.headers["content-type"].startswith("image/svg+xml")
    text = svg.text
    assert "<linearGradient" in text
    assert "&lt;imperdível&gt;" in text and "&amp; cia" in text  # escapado
    assert PNG_1PX in text and "<ellipse" in text

    if design_service._pillow() is None:
        resp = design_client.get(
            f"/api/v1/design/designs/{design['id']}/export?format=png")
        assert resp.status_code == 503  # honesto sem Pillow
    else:
        png = design_client.get(
            f"/api/v1/design/designs/{design['id']}/export?format=png")
        assert png.status_code == 200
        assert png.content[:8] == b"\x89PNG\r\n\x1a\n"
        from PIL import Image
        img = Image.open(io.BytesIO(png.content))
        assert img.size == (1080, 1080)
        # Pixel da caixa ciano (elemento real renderizado).
        r, g, b = img.convert("RGB").getpixel((150, 150))
        assert b > 180 and g > 150
        jpg = design_client.get(
            f"/api/v1/design/designs/{design['id']}/export?format=jpg")
        assert jpg.content[:2] == b"\xff\xd8"
        webp = design_client.get(
            f"/api/v1/design/designs/{design['id']}/export?format=webp")
        assert webp.content[:4] == b"RIFF" and webp.content[8:12] == b"WEBP"
        small = design_client.get(
            f"/api/v1/design/designs/{design['id']}/export?format=png&scale=0.5")
        assert Image.open(io.BytesIO(small.content)).size == (540, 540)

    pdf = design_client.get(
        f"/api/v1/design/designs/{design['id']}/export?format=pdf")
    assert pdf.status_code == 200
    assert pdf.content.startswith(b"%PDF-1.4")
    assert b"/MediaBox [0 0 1080 1080]" in pdf.content
    assert b"/ShadingType 2" in pdf.content
    assert "Promoção".encode("latin-1") in pdf.content

    bad = design_client.get(
        f"/api/v1/design/designs/{design['id']}/export?format=gif")
    assert bad.status_code == 422
    kinds = [r["kind"] for r in db.query_all(
        "SELECT kind FROM usage_ledger WHERE kind = 'design_export'")]
    assert len(kinds) >= 2  # ledger de métrica, sem cota de IA


def test_brand_kit_crud_aplicar_export_import(design_client):
    design = _create(design_client)
    kit_resp = design_client.post("/api/v1/design/brand-kits", json={
        "name": "Lamayo", "slogan": "Imagine. Crie.",
        "colors": {"primary": "#112233", "accent": "#FFAA00",
                   "secondary": "#00AAFF", "background": "#101010",
                   "text": "#EEEEEE"},
        "fonts": {"heading": "Space Grotesk", "body": "Inter"},
        "tone": "direto e premium"})
    assert kit_resp.status_code == 201, kit_resp.text
    kit = kit_resp.json()
    assert kit["colors"]["primary"] == "#112233"

    applied = design_client.post(
        f"/api/v1/design/designs/{design['id']}/apply-brand-kit",
        json={"brand_kit_id": kit["id"]}).json()
    assert applied["brand_kit_id"] == kit["id"]
    canvas = applied["canvas"]
    assert canvas["background"]["gradient"]["from"] == "#101010"
    title = next(e for e in canvas["elements"] if e["name"] == "Título")
    assert title["fill"] == "#EEEEEE"
    assert title["font_family"] == "Space Grotesk"
    footer = [e for e in canvas["elements"] if e.get("role") == "brand_footer"]
    assert len(footer) == 1 and "Lamayo — Imagine. Crie." in footer[0]["text"]
    # Aplicar de novo não duplica a assinatura.
    again = design_client.post(
        f"/api/v1/design/designs/{design['id']}/apply-brand-kit",
        json={"brand_kit_id": kit["id"]}).json()
    assert len([e for e in again["canvas"]["elements"]
                if e.get("role") == "brand_footer"]) == 1

    exported = design_client.get(f"/api/v1/design/brand-kits/{kit['id']}/export")
    data = json.loads(exported.text)
    assert data["name"] == "Lamayo" and "id" not in data
    # Plano free = 1 kit: apaga o original antes de importar a cópia.
    assert design_client.delete(
        f"/api/v1/design/brand-kits/{kit['id']}").status_code == 200
    after = design_client.get(f"/api/v1/design/designs/{design['id']}").json()
    assert after["brand_kit_id"] is None
    imported = design_client.post("/api/v1/design/brand-kits/import",
                                  json={**data, "name": "Lamayo cópia"})
    assert imported.status_code == 201, imported.text
    assert imported.json()["colors"]["accent"] == "#FFAA00"


def test_qualidade_contraste_e_overflow(design_client):
    canvas = _canvas(
        background={"color": "#FFFFFF"},
        elements=[
            {"type": "text", "name": "Apagado", "text": "quase invisível",
             "x": 10, "y": 10, "width": 500, "height": 60,
             "font_size": 20, "fill": "#FEFEFE"},
            {"type": "rect", "name": "Fora", "x": 1000, "y": 1000,
             "width": 300, "height": 300, "fill": "#000000"},
        ])
    design = _create(design_client, canvas=canvas)
    report = design_client.get(
        f"/api/v1/design/designs/{design['id']}/quality").json()
    kinds = {issue["kind"] for issue in report["issues"]}
    assert report["ok"] is False
    assert "contrast" in kinds and "overflow" in kinds
    assert design_service.contrast_ratio("#000000", "#FFFFFF") == pytest.approx(21, abs=0.1)


def test_cotas_designs_e_brand_kits(design_client, monkeypatch):
    monkeypatch.setitem(design_service.DESIGN_LIMITS_BY_PLAN, "business", 2)  # OWNER
    monkeypatch.setitem(design_service.BRAND_KIT_LIMITS_BY_PLAN, "business", 1)
    _create(design_client, name="Um")
    _create(design_client, name="Dois")
    resp = design_client.post("/api/v1/design/designs",
                              json={"name": "Três", "canvas": _canvas()})
    assert resp.status_code == 429
    assert design_client.post("/api/v1/design/brand-kits",
                              json={"name": "Kit 1"}).status_code == 201
    assert design_client.post("/api/v1/design/brand-kits",
                              json={"name": "Kit 2"}).status_code == 429
    usage = design_client.get("/api/v1/design/usage").json()
    assert usage["designs"] == 2 and usage["design_limit"] == 2
    assert usage["design_storage_bytes"] > 0


def test_cartaz_ia_com_duble_rotulado(design_client, monkeypatch):
    async def fake_complete(settings, history, *, mode="balanced"):
        assert "JSON" in history[0]["content"]
        return json.dumps({
            "title": "Inauguração da Barbearia Navalha",
            "subtitle": "Corte com estilo no seu bairro",
            "bullets": ["Primeiro corte com desconto", "Agende pelo app"],
            "cta": "Agende agora"}), {"input_tokens": 10,
                                      "output_tokens": 20, "total_tokens": 30}

    monkeypatch.setattr(ai_service, "complete_chat", fake_complete)
    resp = design_client.post("/api/v1/design/generate-poster", json={
        "prompt": "cartaz de inauguração de barbearia",
        "format": "story", "direction": "DARK_PROFESSIONAL"})
    assert resp.status_code == 201, resp.text
    design = resp.json()
    assert design["source"] == "ai_poster"
    assert design["canvas"]["height"] == 1920
    texts = [e["text"] for e in design["canvas"]["elements"]
             if e["type"] == "text"]
    assert any("Barbearia Navalha" in t for t in texts)
    assert any("Agende agora" in t for t in texts)
    # Editável de verdade: exporta e aceita edição depois.
    assert design_client.get(
        f"/api/v1/design/designs/{design['id']}/export?format=svg"
    ).status_code == 200
    ledger = db.query_all(
        "SELECT kind FROM usage_ledger WHERE kind IN"
        " ('ai_message', 'design_generation')")
    assert {r["kind"] for r in ledger} == {"ai_message", "design_generation"}


def test_cartaz_sem_ia_503_sem_consumir_cota(design_client):
    resp = design_client.post("/api/v1/design/generate-poster", json={
        "prompt": "cartaz de festa junina"})
    assert resp.status_code == 503
    assert design_client.get("/api/v1/design/designs").json()["designs"] == []
    assert db.query_all(
        "SELECT * FROM usage_ledger WHERE kind = 'ai_message'") == []


def test_editor_standalone_existe_e_usa_api():
    path = (Path(__file__).resolve().parent.parent
            / "frontend" / "assets" / "canvas-editor.html")
    html = path.read_text(encoding="utf-8")
    for marker in ("Pandora Canvas", "/api/v1/design", "startDrag",
                   "generate-poster", "apply-brand-kit", "export?format=",
                   "Camadas", "zoom"):
        assert marker in html, marker
    # Sem CDN externo: funciona servido pelo mount /assets da VM.
    assert "http://" not in html and "https://" not in html
