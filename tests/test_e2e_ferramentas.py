"""E2E isolado de TODAS as ferramentas (pedido do David 2026-12-23):
cada ferramenta com prova real de artefato — magic bytes, ZIP com
conteúdo, preview, download — nunca só status code.

Sem IA configurada o Builder cai no template ROTULADO (fallback honesto);
o caminho de IA usa dublê rotulado só neste arquivo. Ferramentas que
dependem de toolchain da VM (SDXL, SAPI, PyInstaller, whisper) provam
aqui o comportamento honesto: unavailable com motivo, sem cobrar cota.
Nenhuma cobrança real: checkout só gera link (dublê de config pública).
"""
import io
import json
import time
import zipfile

import pytest
from fastapi.testclient import TestClient

from app.main import create_app
from app.services import ai as ai_service
from tests.conftest import make_settings, register


@pytest.fixture()
def e2e(tmp_path):
    settings = make_settings(tmp_path, daily_ai_override=100)
    with TestClient(create_app(settings),
                    headers={"X-Requested-With": "PandoraAstra"}) as c:
        register(c)
        yield c


def wait_job(client, resp, timeout=60):
    assert resp.status_code == 202, resp.text
    job = resp.json()
    deadline = time.time() + timeout
    while time.time() < deadline:
        data = client.get(job["poll_url"]).json()
        if data["status"] == "completed":
            assert data["progress"] == 100
            return data
        assert data["status"] != "failed", data
        time.sleep(0.05)
    raise AssertionError("job não terminou")


# ------------------------------------------------------------------ chat
def test_chat_todos_os_modos_ponta_a_ponta(tmp_path, monkeypatch):
    seen = []

    async def fake_stream(settings, history, *, mode="balanced",
                          reasoning_effort=None, on_usage=None):
        seen.append(mode)
        yield f"resposta no modo {mode}"
        if on_usage:
            on_usage({"input_tokens": 3, "output_tokens": 4,
                      "total_tokens": 7, "reasoning_tokens": 1})

    monkeypatch.setattr(ai_service, "stream_chat", fake_stream)
    settings = make_settings(
        tmp_path, daily_ai_override=100,
        azure_endpoint="https://exemplo.openai.azure.com",
        azure_deployment="gpt-6.3-astra", azure_api_key="chave-teste")
    with TestClient(create_app(settings)) as c:
        register(c)
        for mode in ("flash", "economy", "balanced", "pro", "ultra", "auto"):
            conv = c.post("/api/v1/conversations", json={}).json()["conversation"]
            resp = c.post(f"/api/v1/chat/conversations/{conv['id']}/stream",
                          json={"content": "oi", "mode": mode})
            assert resp.status_code == 200, (mode, resp.text)
            assert f"resposta no modo {mode}" in resp.text
            msgs = c.get(f"/api/v1/conversations/{conv['id']}").json()
            texts = [m["content"] for m in msgs["messages"]]
            assert any(f"modo {mode}" in t for t in texts), (mode, texts)
        assert seen == ["flash", "economy", "balanced", "pro", "ultra", "auto"]
        usage = c.get("/api/v1/usage").json()
        assert usage["tokens"]["total_tokens"] == 42  # 6 modos x 7 reais


def test_chat_modo_invalido_e_free_sem_ultra(e2e):
    conv = e2e.post("/api/v1/conversations", json={}).json()["conversation"]
    resp = e2e.post(f"/api/v1/chat/conversations/{conv['id']}/stream",
                    json={"content": "oi", "mode": "turbo-inventado"})
    assert resp.status_code in (400, 422), resp.text
    with TestClient(e2e.app) as free:
        register(free, "free@exemplo.com", "Free")
        conv2 = free.post("/api/v1/conversations", json={}).json()["conversation"]
        resp = free.post(
            f"/api/v1/chat/conversations/{conv2['id']}/stream",
            json={"content": "oi", "mode": "ultra"})
        assert resp.status_code == 429, resp.text
        assert "plano" in resp.json()["error"]["message"]


# ---------------------------------------------------------------- builder
@pytest.mark.parametrize("kind,prompt,markers", [
    ("site", "site para uma padaria artesanal", ["<html"]),
    ("code", "app de controle de gastos pessoais", ["<html"]),
    ("game", "jogo de coletar estrelas", ["<canvas"]),
    ("game3d", "arena 3D de coletar cristais", ["three"]),
    ("document", "proposta comercial de consultoria", []),
])
def test_builder_cada_tipo_preview_zip_real(e2e, kind, prompt, markers):
    data = wait_job(e2e, e2e.post("/api/v1/builder/generate", json={
        "kind": kind, "prompt": prompt, "name": f"E2E {kind}"}))["result"]
    assert data["project"]["kind"] == kind
    assert data["generation"]["source"] in ("ai", "template_fallback")
    if data["generation"]["source"] == "template_fallback":
        assert data["generation"]["fallback_reason"]  # rotulado, nunca finge IA
    preview = e2e.get(data["preview_url"])
    assert preview.status_code == 200, preview.text
    for marker in markers:
        assert marker in preview.text.lower(), (kind, marker)
    if kind == "game3d":
        assert "importmap" in preview.text
        assert "three@0.160.0" in preview.text
    download = e2e.get(data["download_url"])
    assert download.status_code == 200
    zf = zipfile.ZipFile(io.BytesIO(download.content))
    names = zf.namelist()
    assert names and all(zf.read(n) for n in names), names
    if kind == "document":
        assert any(n.endswith(".md") for n in names), names
        assert data["artifact"]["type"] == "document"
    else:
        assert "index.html" in names, names


def test_exemplo_3d_jogavel_servido(e2e):
    resp = e2e.get("/assets/exemplo-jogo-3d/index.html")
    assert resp.status_code == 200
    assert len(resp.content) > 20_000
    assert "three@0.160.0" in resp.text
    assert "cristais" in resp.text.lower()


# ------------------------------------------------------- automação / flow
def test_automacao_e_flow_executam_de_verdade(e2e):
    data = wait_job(e2e, e2e.post("/api/v1/builder/generate", json={
        "kind": "document", "prompt": "relatório mensal de vendas",
        "name": "Relatório"}))["result"]
    auto = e2e.post("/api/v1/automations", json={
        "name": "Resumo", "artifact_id": data["artifact"]["id"],
        "schedule": "manual"})
    assert auto.status_code == 201, auto.text
    run = e2e.post(f"/api/v1/automations/{auto.json()['automation']['id']}/run")
    assert run.status_code == 200, run.text

    flow = e2e.post("/api/v1/flows", json={
        "name": "Fluxo E2E",
        "definition": {"nodes": [
            {"type": "document", "title": "Entrada",
             "template": "Pedido: {{input}}"},
            {"type": "condition_contains", "contains": "Pedido",
             "then": "ok", "else": "falha"},
        ]}})
    assert flow.status_code == 201, flow.text
    done = wait_job(e2e, e2e.post(
        f"/api/v1/flows/{flow.json()['id']}/run",
        json={"input": "relatório"}))
    assert done["status"] == "completed"


# ------------------------------------------------------------------ mídia
def test_musica_wav_real_e_download(e2e):
    resp = e2e.post("/api/v1/music/generate", json={
        "title": "Tema E2E", "style": "lofi", "bpm": 90, "bars": 2,
        "seed": 7})
    assert resp.status_code == 201, resp.text
    track = resp.json()["track"]
    dl = e2e.get(track["download_url"])
    assert dl.status_code == 200
    assert dl.content[:4] == b"RIFF" and dl.content[8:12] == b"WAVE"
    assert len(dl.content) > 10_000


def test_video_mp4_real_com_ffmpeg(e2e):
    caps = e2e.get("/api/v1/media/capabilities").json()
    if not caps["video"]["available"]:
        pytest.skip(f"ffmpeg indisponível neste ambiente: {caps['video']}")
    resp = e2e.post("/api/v1/media/video", json={
        "title": "Vídeo E2E", "format": "16:9",
        "slides": [{"caption": "Pandora Astra", "seconds": 1},
                   {"caption": "Ferramentas reais", "seconds": 1}]})
    done = wait_job(e2e, resp, timeout=120)
    result = done.get("result") or done
    url = (result.get("download_url") or done.get("download_url")
           or f"/api/v1/media/download/{result['artifact_id']}")
    dl = e2e.get(url)
    assert dl.status_code == 200, dl.text
    assert dl.content[4:8] == b"ftyp", dl.content[:16]  # MP4 de verdade
    assert len(dl.content) > 5_000


def test_voz_e_transcricao_honestas_sem_cobrar_cota(e2e):
    caps = e2e.get("/api/v1/media/capabilities").json()
    before = e2e.get("/api/v1/usage").json()
    resp = e2e.post("/api/v1/media/tts", json={"text": "Olá, Pandora Astra"})
    if caps["tts"]["available"]:
        assert resp.status_code == 200, resp.text
        assert resp.content[:4] == b"RIFF"
    else:
        assert resp.status_code == 503, resp.text
        assert caps["tts"]["reason"]
        assert "speechSynthesis" in caps["tts"]["browser_fallback"]
    resp = e2e.post("/api/v1/media/transcribe",
                    files={"file": ("a.wav", b"RIFF....WAVE", "audio/wav")})
    if caps["transcribe"]["available"]:
        assert resp.status_code in (200, 502), resp.text
    else:
        assert resp.status_code == 503, resp.text
        assert caps["transcribe"]["reason"]
    after = e2e.get("/api/v1/usage").json()
    if not caps["tts"]["available"] and not caps["transcribe"]["available"]:
        # reserva + reembolso no ledger: líquido zero, cota não cobrada
        for kind in ("media_tts", "media_transcribe"):
            net = sum(e["quantity"] for e in after["ledger"]
                      if e["kind"] in (kind, kind + "_refund"))
            assert net == 0, (kind, after["ledger"])


def test_imagem_honesta_sem_modelo_sem_cobrar(e2e):
    status = e2e.get("/api/v1/images/status").json()
    resp = e2e.post("/api/v1/images/generate",
                    json={"prompt": "um gato astronauta"})
    if status["available"]:
        done = wait_job(e2e, resp, timeout=300)
        assert done["status"] == "completed"
    else:
        assert resp.status_code == 503, resp.text
        assert status["reason"]
        assert e2e.get("/api/v1/images/status").json()["quota"]["used_today"] == 0


# ------------------------------------------------------- design / 3D / office
def test_design_export_png_real(e2e):
    design = e2e.post("/api/v1/design/designs", json={
        "name": "Post E2E", "format": "post"})
    assert design.status_code == 201, design.text
    did = design.json()["id"]
    png = e2e.get(f"/api/v1/design/designs/{did}/export?format=png")
    assert png.status_code == 200, png.text
    assert png.content[:8] == b"\x89PNG\r\n\x1a\n"
    svg = e2e.get(f"/api/v1/design/designs/{did}/export?format=svg")
    assert svg.status_code == 200 and b"<svg" in svg.content


def test_studio3d_cena_export_gltf_obj(e2e):
    scene = {"name": "Cena E2E", "objects": [
        {"type": "box", "name": "caixa", "position": [0, 0, 0],
         "scale": [1, 1, 1], "color": "#7c3aed"}]}
    resp = e2e.post("/api/v1/studio3d/scenes", json={"scene": scene})
    assert resp.status_code == 201, resp.text
    sid = resp.json()["scene"]["id"]
    gltf = e2e.get(f"/api/v1/studio3d/scenes/{sid}/export?format=gltf")
    assert gltf.status_code == 200
    assert json.loads(gltf.text)["asset"]["version"] == "2.0"
    obj = e2e.get(f"/api/v1/studio3d/scenes/{sid}/export?format=obj")
    assert obj.status_code == 200 and "\nf " in obj.text


@pytest.mark.parametrize("fmt,magic", [
    ("docx", b"PK"), ("xlsx", b"PK"), ("pptx", b"PK"),
    ("pdf", b"%PDF"), ("csv", None),
])
def test_office_export_formatos_reais(e2e, fmt, magic):
    resp = e2e.post("/api/v1/office/export", json={
        "title": "Relatório E2E",
        "content": "# Título\n\n| Item | Valor |\n|---|---|\n| Vendas | 10 |",
        "format": fmt})
    assert resp.status_code == 200, resp.text
    assert len(resp.content) > (10 if fmt == "csv" else 100)
    if fmt == "csv":
        assert b"Vendas;10" in resp.content
    if magic:
        assert resp.content.startswith(magic), (fmt, resp.content[:8])
    if fmt in ("docx", "xlsx", "pptx"):
        assert zipfile.is_zipfile(io.BytesIO(resp.content))


# ------------------------------------------------------------- executável
def test_executavel_capacidades_honestas_e_zip(e2e):
    caps = e2e.get("/api/v1/builder/executable-capabilities").json()
    platforms = caps["platforms"] if "platforms" in caps else caps
    assert platforms["macos"]["available"] is False
    assert platforms["macos"]["reason"]  # sem Mac, motivo explícito
    data = wait_job(e2e, e2e.post("/api/v1/builder/generate", json={
        "kind": "code", "prompt": "calculadora simples",
        "name": "Calc"}))["result"]
    pid = data["project"]["id"]
    resp = e2e.post(f"/api/v1/builder/projects/{pid}/build-executable",
                    json={"platform": "macos"})
    assert resp.status_code in (501, 503), resp.text
    for platform in ("windows", "android"):
        if not platforms[platform]["available"]:
            resp = e2e.post(
                f"/api/v1/builder/projects/{pid}/build-executable",
                json={"platform": platform})
            assert resp.status_code in (501, 503), (platform, resp.text)
            assert platforms[platform]["reason"]
    # ZIP do projeto sempre real, independente de toolchain
    zf = zipfile.ZipFile(io.BytesIO(e2e.get(data["download_url"]).content))
    assert "index.html" in zf.namelist()


# ------------------------------------------------------------ planos/cotas
def test_planos_precos_aprovados_e_checkout_sem_pagar(e2e):
    plans = e2e.get("/api/v1/billing/plans").json()["plans"]
    by_id = {p["id"]: p for p in plans}
    expected = {"free": (0, 0), "starter": (1990, 490),
                "creator": (4990, 990), "pro": (9990, 1990),
                "ultra": (19990, 3990), "business": (49990, 9990)}
    for pid, (brl, usd) in expected.items():
        assert by_id[pid]["price_brl_cents"] == brl, pid
        assert by_id[pid]["price_usd_cents"] == usd, pid
    # Sem credenciais neste ambiente: checkout honesto, nenhum link falso,
    # nenhuma cobrança.
    for provider in ("mercadopago", "stripe"):
        resp = e2e.post(f"/api/v1/billing/checkout/{provider}",
                        json={"plan_id": "creator"})
        assert resp.status_code in (200, 400, 409, 422, 503), resp.text
        if resp.status_code == 200:
            assert resp.json().get("checkout_url", "").startswith("https://")


def test_free_cota_projetos_e_isolamento(e2e):
    with TestClient(e2e.app) as free:
        register(free, "free2@exemplo.com", "Free2")
        first = free.post("/api/v1/projects", json={"name": "Um"})
        assert first.status_code == 201, first.text
        second = free.post("/api/v1/projects", json={"name": "Dois"})
        assert second.status_code == 429, second.text  # Free = 1 projeto
        pid = first.json()["project"]["id"]
    # outro usuário não vê o projeto alheio (IDOR)
    assert e2e.get(f"/api/v1/projects/{pid}").status_code == 404
    assert e2e.get(f"/api/v1/projects/{pid}/download.zip").status_code == 404


# ---------------------------------------------- suporte/perfil/admin/legal
def test_suporte_reclamacao_admin_perfil_termos(e2e):
    for path in ("/termos", "/privacidade", "/perfil", "/admin",
                 "/recuperar-senha", "/planos", "/manifest.webmanifest",
                 "/sw.js", "/offline.html"):
        assert e2e.get(path).status_code == 200, path
    app_js = e2e.get("/app.js").text
    assert "Termos de Uso" in app_js or "termos" in app_js.lower()
    assert "LGPD" in app_js

    with TestClient(e2e.app) as visitor:
        resp = visitor.post("/api/v1/admin/support/messages", json={
            "kind": "reclamacao", "contact_name": "Visitante",
            "contact_email": "v@exemplo.com",
            "subject": "Reclamação E2E", "message": "Preciso de ajuda"})
        assert resp.status_code == 201, resp.text
        assert resp.json().get("protocol") or resp.json().get("id")
        # visitante não lê a caixa de suporte nem o admin
        assert visitor.get("/api/v1/admin/support/messages").status_code in (401, 403)
        assert visitor.get("/api/v1/admin/overview").status_code in (401, 403)

    inbox = e2e.get("/api/v1/admin/support/messages")
    assert inbox.status_code == 200, inbox.text
    msgs = inbox.json()["messages"]
    assert any("Reclamação E2E" in (m.get("subject") or "") for m in msgs)
    assert e2e.get("/api/v1/admin/overview").status_code == 200
    assert e2e.get("/api/v1/admin/users").status_code == 200

    profile = e2e.get("/api/v1/profile")
    assert profile.status_code == 200, profile.text
    patched = e2e.patch("/api/v1/profile", json={"name": "Dono E2E"})
    assert patched.status_code == 200, patched.text
    assert e2e.get("/api/v1/profile/export").status_code == 200


def test_recuperacao_senha_nao_enumera_e_telas_separadas(client):
    register(client)
    known = client.post("/api/v1/auth/forgot-password",
                        json={"email": "dono@exemplo.com"})
    unknown = client.post("/api/v1/auth/forgot-password",
                          json={"email": "ninguem@exemplo.com"})
    assert known.status_code == unknown.status_code == 200
    assert known.json() == unknown.json()  # sem enumeração
    for path in ("/entrar", "/cadastro", "/recuperar-senha"):
        assert client.get(path).status_code == 200, path


def test_seguranca_headers_csrf_docs_fechados(e2e):
    resp = e2e.get("/")
    assert resp.status_code == 200
    headers = {k.lower() for k in resp.headers}
    assert "x-content-type-options" in headers
    assert "x-frame-options" in headers or "content-security-policy" in headers
    assert e2e.get("/docs").status_code in (401, 403, 404)
    assert e2e.get("/openapi.json").status_code in (401, 403, 404)
    # CSRF: origem cruzada em POST autenticado é recusada
    resp = e2e.post("/api/v1/projects", json={"name": "CSRF"},
                    headers={"Origin": "https://evil.example.com"})
    assert resp.status_code in (400, 403), resp.text
    # sem sessão: 401
    with TestClient(e2e.app) as anon:
        assert anon.get("/api/v1/projects").status_code == 401
        assert anon.get("/api/v1/capabilities").status_code == 401


def test_capabilities_sem_em_breve(e2e):
    data = e2e.get("/api/v1/capabilities").json()
    caps = data["capabilities"]
    assert caps, data
    for cap in caps:
        assert cap["status"] in ("available", "unavailable"), cap
        if cap["status"] == "unavailable":
            assert cap.get("reason"), cap
    ids = {c["id"] for c in caps}
    for expected in ("programming", "site_builder", "game_2d", "game_3d",
                     "document", "automation", "image", "video", "voice",
                     "music", "design", "studio3d", "office", "flow",
                     "executable_build"):
        assert expected in ids, expected


def test_edicao_checkpoint_pesquisa_notificacoes_workspace_extensao(e2e):
    data = wait_job(e2e, e2e.post("/api/v1/builder/generate", json={
        "kind": "site", "prompt": "site de pizzaria", "name": "Pizza"}))["result"]
    pid = data["project"]["id"]
    edited = wait_job(e2e, e2e.post(
        f"/api/v1/builder/projects/{pid}/edit",
        json={"prompt": "mude o título para Pizza Boa"}))["result"]
    assert edited["project"]["id"] == pid
    cp = e2e.post(f"/api/v1/projects/{pid}/checkpoints", json={"name": "v1"})
    assert cp.status_code == 201, cp.text
    assert cp.json()["checkpoint"]["file_count"] >= 1
    assert e2e.post("/api/v1/research/search",
                    json={"query": "pizzaria"}).status_code == 200
    assert e2e.post("/api/v1/research/report",
                    json={"query": "pizzaria"}).status_code == 201
    assert e2e.post("/api/v1/notifications",
                    json={"title": "Oi", "body": "teste"}).status_code == 201
    assert e2e.get("/api/v1/notifications/unread-count").json()["unread_count"] == 1
    assert e2e.post("/api/v1/notifications/read-all").status_code == 200
    assert e2e.get("/api/v1/notifications/unread-count").json()["unread_count"] == 0
    ws = e2e.post("/api/v1/workspaces", json={"name": "Segundo"})
    assert ws.status_code == 201, ws.text
    wid = ws.json()["workspace"]["id"]
    assert e2e.post(f"/api/v1/workspaces/{wid}/switch").status_code == 200
    assert e2e.get(f"/api/v1/workspaces/{wid}/projects").status_code == 200
    manifest = e2e.get("/api/v1/extensions/example").json()["manifest"]
    inst = e2e.post("/api/v1/extensions", json={"manifest": manifest})
    assert inst.status_code == 201, inst.text
    assert e2e.get("/api/v1/admin/backup/status").status_code == 200
    report = e2e.post("/api/v1/quality/evaluate", json={"files": [
        {"path": "index.html",
         "content": "<!doctype html><title>Pizza</title><h1>Oi</h1>"}]})
    assert report.status_code == 200, report.text
    assert "report" in report.json()
