"""v0.8 produtividade/exportação + biblioteca de prompts.

App montado só com auth/artifacts/projects/office (a integração em
app/main.py é do coordenador): prova os geradores stdlib (zip OOXML abre,
XML válido, conteúdo presente; PDF paginado com xref) e os endpoints com
isolamento por usuário e cotas.
"""
import io
import re
import zipfile
import zlib
from xml.etree import ElementTree as ET

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from app import db
from app.config import Settings
from app.routers import artifacts, auth, office, projects
from app.services import office as office_service
from app.services import prompt_library

MD = (
    "# Relatório Mensal\n\n"
    "Texto com **negrito** e acentuação.\n\n"
    "- item um\n- item dois\n\n"
    "| nome | valor |\n|---|---|\n| Ana | 1,5 |\n| Beto | 2,5 |\n\n"
    "## Conclusão\n\n- slide final\n"
)
CSV = "nome;idade;salario\nAna;30;1.500,50\nBeto;40;2.500,50\nCida;;\n"


@pytest.fixture()
def app(tmp_path):
    settings = Settings(
        host="127.0.0.1", port=8123,
        data_dir=tmp_path / "data",
        storage_dir=tmp_path / "data" / "storage",
        max_upload_bytes=1024 * 1024, session_ttl_hours=24,
        cookie_secure=False, azure_endpoint="", azure_deployment="",
        azure_api_key="", azure_use_managed_identity=False,
        azure_api_version="", mercadopago_token="", stripe_secret_key="",
        daily_ai_override=None)
    db.init_db(settings.db_path)
    application = FastAPI()
    application.state.settings = settings
    for module in (auth, artifacts, projects, office):
        application.include_router(module.router)
    return application


def _register(app, email="dono@exemplo.com"):
    client = TestClient(app)
    resp = client.post("/api/v1/auth/register", json={
        "name": "Dono", "email": email, "password": "senha-forte-1",
        "accept_terms": True})
    assert resp.status_code == 201, resp.text
    return client


@pytest.fixture()
def owner(app):
    return _register(app)


def _zip_text(data: bytes, name: str) -> str:
    with zipfile.ZipFile(io.BytesIO(data)) as zf:
        assert zf.testzip() is None
        return zf.read(name).decode("utf-8")


def _assert_valid_ooxml(data: bytes) -> list[str]:
    with zipfile.ZipFile(io.BytesIO(data)) as zf:
        assert zf.testzip() is None
        names = zf.namelist()
        assert "[Content_Types].xml" in names
        for name in names:
            if name.endswith((".xml", ".rels")):
                ET.fromstring(zf.read(name))  # XML bem formado
    return names


# --------------------------------------------------------------------------
# Geradores (unidade)
# --------------------------------------------------------------------------
def test_docx_valido_com_conteudo():
    data, media, ext = office_service.export_document(
        "Relatório Mensal", MD, "docx")
    assert ext == "docx" and "wordprocessingml" in media
    assert data[:2] == b"PK"
    _assert_valid_ooxml(data)
    document = _zip_text(data, "word/document.xml")
    for expected in ("Relatório Mensal", "negrito", "item um", "Ana",
                     "Conclusão"):
        assert expected in document
    assert "<w:b/>" in document  # negrito real
    assert "<w:tbl>" in document  # tabela real


def test_xlsx_de_tabela_markdown_e_de_csv_com_numeros():
    data, _, _ = office_service.export_document("Vendas", MD, "xlsx")
    _assert_valid_ooxml(data)
    sheet = _zip_text(data, "xl/worksheets/sheet1.xml")
    assert "Ana" in sheet and "<v>1.5</v>" in sheet  # célula numérica
    assert "autoFilter" in sheet
    data2, _, _ = office_service.export_document("Dados", CSV, "xlsx")
    sheet2 = _zip_text(data2, "xl/worksheets/sheet1.xml")
    assert "<v>1500.5</v>" in sheet2  # 1.500,50 (BR) vira número


def test_pptx_dois_slides():
    data, _, _ = office_service.export_document("Apresentação", MD, "pptx")
    names = _assert_valid_ooxml(data)
    assert "ppt/slides/slide1.xml" in names
    assert "ppt/slides/slide2.xml" in names
    assert "ppt/slides/slide3.xml" not in names
    assert "Relatório Mensal" in _zip_text(data, "ppt/slides/slide1.xml")
    assert "slide final" in _zip_text(data, "ppt/slides/slide2.xml")
    assert "1/2" in _zip_text(data, "ppt/slides/slide1.xml")


def test_pdf_paginado_com_texto_e_xref():
    longo = "\n\n".join(
        f"Parágrafo {i} com texto suficiente para ocupar linhas e "
        "paginar o documento gerado." for i in range(1, 80))
    data = office_service.make_pdf("Documento Longo", longo)
    assert data.startswith(b"%PDF-1.4")
    assert data.rstrip().endswith(b"%%EOF")
    count = int(re.search(rb"/Count (\d+)", data).group(1))
    assert count >= 3
    xref_at = int(re.search(rb"startxref\n(\d+)", data).group(1))
    assert data[xref_at:xref_at + 4] == b"xref"
    streams = b"".join(
        zlib.decompress(m.group(1))
        for m in re.finditer(rb"stream\n(.*?)endstream", data, re.S)
        if m.group(1).strip())
    assert "Documento Longo".encode("cp1252") in streams
    assert "Página 1 de".encode("cp1252") in streams


def test_csv_export_e_resumo_estatistico():
    data, media, _ = office_service.export_document("Dados", CSV, "csv")
    assert "text/csv" in media
    assert data.decode("utf-8-sig").splitlines()[0] == "nome;idade;salario"
    summary = office_service.summarize_csv(CSV)
    assert summary["rows"] == 3 and summary["columns"] == 3
    assert summary["delimiter"] == ";"
    idade = summary["column_stats"][1]
    assert idade["non_empty"] == 2 and idade["empty"] == 1
    assert idade["mean"] == 35.0 and idade["min"] == 30.0
    assert idade["max"] == 40.0 and idade["median"] == 35.0
    salario = summary["column_stats"][2]
    assert salario["sum"] == 4001.0 and salario["mean"] == 2000.5
    nome = summary["column_stats"][0]
    assert nome["numeric_count"] == 0 and nome["distinct"] == 3


def test_erros_honestos_dos_geradores():
    with pytest.raises(office_service.OfficeError):
        office_service.export_document("X", "   ", "docx")
    with pytest.raises(office_service.OfficeError):
        office_service.export_document("X", "texto", "odt")
    with pytest.raises(office_service.OfficeError):
        office_service.summarize_csv("")


# --------------------------------------------------------------------------
# Endpoints de exportação/importação
# --------------------------------------------------------------------------
@pytest.mark.parametrize("fmt", ["docx", "xlsx", "pptx", "pdf", "csv"])
def test_export_endpoint_todos_formatos(owner, fmt):
    resp = owner.post("/api/v1/office/export", json={
        "title": "Relatório Mensal", "content": MD, "format": fmt})
    assert resp.status_code == 200, resp.text
    assert resp.headers["content-disposition"] == \
        f'attachment; filename="Relatorio-Mensal.{fmt}"'
    assert len(resp.content) > 10
    if fmt == "csv":
        assert b"Ana;1,5" in resp.content
    if fmt in ("docx", "xlsx", "pptx"):
        _assert_valid_ooxml(resp.content)
    if fmt == "pdf":
        assert resp.content.startswith(b"%PDF")


def test_export_exige_login_e_formato_valido(app, owner):
    anon = TestClient(app)
    assert anon.post("/api/v1/office/export", json={
        "title": "X", "content": "oi", "format": "docx"}
    ).status_code == 401
    resp = owner.post("/api/v1/office/export", json={
        "title": "X", "content": "oi", "format": "odt"})
    assert resp.status_code == 422
    assert "docx" in resp.json()["detail"]


def test_export_artefato_e_projeto_com_isolamento(app, owner):
    artifact = owner.post("/api/v1/artifacts", json={
        "name": "Proposta", "type": "document", "content": MD})
    assert artifact.status_code == 201, artifact.text
    artifact_id = artifact.json()["artifact"]["id"]
    resp = owner.get(f"/api/v1/office/artifacts/{artifact_id}/export",
                     params={"format": "docx"})
    assert resp.status_code == 200
    assert "Proposta" in _zip_text(resp.content, "word/document.xml")

    project = owner.post("/api/v1/projects", json={
        "name": "Meu Projeto", "description": "Descrição do projeto"})
    assert project.status_code == 201, project.text
    project_id = project.json()["project"]["id"]
    saved = owner.put(f"/api/v1/projects/{project_id}/files", json={
        "path": "main.py", "content": "print('ola')\n"})
    assert saved.status_code == 200, saved.text
    resp = owner.get(f"/api/v1/office/projects/{project_id}/export",
                     params={"format": "pdf"})
    assert resp.status_code == 200 and resp.content.startswith(b"%PDF")
    resp = owner.get(f"/api/v1/office/projects/{project_id}/export",
                     params={"format": "xlsx"})
    sheet = _zip_text(resp.content, "xl/worksheets/sheet1.xml")
    assert "main.py" in sheet and "arquivo" in sheet

    other = _register(app, "outro@exemplo.com")
    assert other.get(
        f"/api/v1/office/artifacts/{artifact_id}/export"
    ).status_code == 404
    assert other.get(
        f"/api/v1/office/projects/{project_id}/export"
    ).status_code == 404


def test_csv_summary_json_e_upload(owner):
    resp = owner.post("/api/v1/office/csv/summary",
                      json={"content": CSV})
    assert resp.status_code == 200, resp.text
    assert resp.json()["summary"]["rows"] == 3
    resp = owner.post(
        "/api/v1/office/csv/summary/upload",
        files={"file": ("dados.csv", CSV.encode("utf-8"), "text/csv")})
    assert resp.status_code == 200, resp.text
    assert resp.json()["filename"] == "dados.csv"
    assert resp.json()["summary"]["column_stats"][1]["mean"] == 35.0
    resp = owner.post("/api/v1/office/csv/summary",
                      json={"content": "  "})
    assert resp.status_code == 422


# --------------------------------------------------------------------------
# Biblioteca de prompts
# --------------------------------------------------------------------------
def test_prompts_crud_categorias_favoritos_uso(app, owner):
    created = owner.post("/api/v1/office/prompts", json={
        "title": "Resumo executivo",
        "content": "Resuma o texto em 5 tópicos: {texto}",
        "category": "Trabalho", "tags": ["resumo", "reunião"],
        "favorite": True})
    assert created.status_code == 201, created.text
    prompt = created.json()["prompt"]
    assert prompt["category"] == "trabalho"
    assert prompt["favorite"] is True and prompt["use_count"] == 0
    prompt_id = prompt["id"]

    second = owner.post("/api/v1/office/prompts", json={
        "title": "Ideias de post", "content": "Gere 10 ideias sobre {tema}",
        "category": "marketing"})
    assert second.status_code == 201

    listed = owner.get("/api/v1/office/prompts").json()["prompts"]
    assert [p["id"] for p in listed][0] == prompt_id  # favorito primeiro
    filtered = owner.get("/api/v1/office/prompts",
                         params={"category": "marketing"}).json()["prompts"]
    assert len(filtered) == 1
    searched = owner.get("/api/v1/office/prompts",
                         params={"q": "executivo"}).json()["prompts"]
    assert len(searched) == 1
    categories = owner.get(
        "/api/v1/office/prompts/categories").json()["categories"]
    assert {c["category"] for c in categories} == {"trabalho", "marketing"}

    used = owner.post(f"/api/v1/office/prompts/{prompt_id}/use")
    assert used.json()["prompt"]["use_count"] == 1
    toggled = owner.post(f"/api/v1/office/prompts/{prompt_id}/favorite")
    assert toggled.json()["prompt"]["favorite"] is False
    patched = owner.patch(f"/api/v1/office/prompts/{prompt_id}", json={
        "title": "Resumo curto", "tags": ["resumo"]})
    assert patched.json()["prompt"]["title"] == "Resumo curto"
    assert patched.json()["prompt"]["tags"] == ["resumo"]

    usage = owner.get("/api/v1/office/prompts/usage").json()["usage"]
    assert usage["items"] == 2 and usage["item_limit"] == 10_000  # OWNER Business
    assert usage["prompts_bytes"] > 0
    assert usage["storage_used_bytes"] >= usage["prompts_bytes"]

    # Isolamento: outro usuário não vê nem apaga.
    other = _register(app, "outro@exemplo.com")
    assert other.get("/api/v1/office/prompts").json()["prompts"] == []
    assert other.get(f"/api/v1/office/prompts/{prompt_id}").status_code == 404
    assert other.delete(
        f"/api/v1/office/prompts/{prompt_id}").status_code == 404

    assert owner.delete(
        f"/api/v1/office/prompts/{prompt_id}").status_code == 200
    assert owner.get(f"/api/v1/office/prompts/{prompt_id}").status_code == 404


def test_prompts_cota_itens_e_armazenamento(owner, monkeypatch):
    monkeypatch.setitem(prompt_library.ITEM_LIMITS_BY_PLAN, "business", 2)  # OWNER
    for index in range(2):
        resp = owner.post("/api/v1/office/prompts", json={
            "title": f"P{index}", "content": "conteúdo"})
        assert resp.status_code == 201, resp.text
    resp = owner.post("/api/v1/office/prompts", json={
        "title": "P3", "content": "conteúdo"})
    assert resp.status_code == 429
    assert "Limite de 2 prompts" in resp.json()["detail"]

    monkeypatch.setitem(prompt_library.ITEM_LIMITS_BY_PLAN, "business", 50)
    db.execute("UPDATE plans SET storage_bytes = 10 WHERE id = 'business'")
    resp = owner.post("/api/v1/office/prompts", json={
        "title": "Grande", "content": "x" * 500})
    assert resp.status_code == 429
    assert "armazenamento" in resp.json()["detail"]
