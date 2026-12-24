"""Fechamento das pendências da auditoria 2026-12-23 + prova real das
ferramentas visíveis: nenhum serviço em ``coming_soon``/"em breve",
cotas atômicas em todos os serviços, melhoria automática (§73),
alertas de observabilidade, status de backup (OWNER) e execução real
(música WAV, Office, design, 3D, pesquisa, flow, vídeo ffmpeg,
extensões, IA local, workspaces, notificações)."""
import threading
import time
from pathlib import Path

from app import db
from app.services import governor, observability
from app.services.quotas import (QuotaExceeded, record_usage,
                                 reserve_daily_kind, used_today_kind)
from tests.conftest import make_settings, register

ROOT = Path(__file__).resolve().parent.parent


def _poll(client, url, timeout=90):
    deadline = time.time() + timeout
    while time.time() < deadline:
        data = client.get(url).json()
        if data["status"] in ("completed", "failed"):
            return data
        time.sleep(0.1)
    raise AssertionError(f"job não terminou: {url}")


def test_nenhum_servico_visivel_em_breve(owner):
    for folder in ("app", "frontend"):
        for path in (ROOT / folder).rglob("*"):
            if path.is_file() and path.suffix in (".py", ".js", ".html"):
                text = path.read_text("utf-8", errors="ignore").lower()
                assert "coming_soon" not in text, path
                assert "em breve" not in text, path
    caps = owner.get("/api/v1/capabilities").json()["capabilities"]
    ids = {c["id"] for c in caps}
    assert {"chat", "programming", "site_builder", "game_2d", "game_3d",
            "document", "automation", "image", "executable_build",
            "video", "voice", "transcribe", "design", "music",
            "studio3d", "research", "flow", "office", "prompt_library",
            "workspaces", "local_ai", "extensions", "quality", "mfa",
            "backup", "notifications"} <= ids
    for cap in caps:
        assert cap["status"] in ("available", "unavailable"), cap
        if cap["status"] == "unavailable":
            assert cap.get("reason"), cap  # motivo honesto, nunca vazio


def test_reserva_de_cota_atomica_sob_concorrencia(owner, tmp_path):
    user = db.query_one("SELECT * FROM users ORDER BY id LIMIT 1")
    settings = make_settings(tmp_path)
    workspace_id = db.query_one(
        "SELECT id FROM workspaces ORDER BY id LIMIT 1")["id"]
    results = []

    def worker():
        try:
            reserve_daily_kind(settings, user, workspace_id,
                               "teste_concorrencia", "testes", limit=5)
            results.append("ok")
        except QuotaExceeded:
            results.append("429")

    threads = [threading.Thread(target=worker) for _ in range(20)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()
    assert results.count("ok") == 5
    assert used_today_kind(user["id"], "teste_concorrencia") == 5


def test_exportacao_office_respeita_cota_do_plano(owner):
    # Usuário comum Free (OWNER tem cota Business desde 2026-12-24).
    owner.post("/api/v1/auth/logout")
    register(owner, email="comum@exemplo.com", name="Comum")
    user = db.query_one("SELECT * FROM users WHERE email=?",
                        ("comum@exemplo.com",))
    workspace_id = db.query_one(
        "SELECT id FROM workspaces WHERE owner_id=?", (user["id"],))["id"]
    # Free: 5/dia x multiplicador 10 = 50 exportações Office/dia.
    for _ in range(50):
        record_usage(user["id"], workspace_id, "office_export", 1, {})
    resp = owner.post("/api/v1/office/export", json={
        "title": "Doc", "content": "# Olá", "format": "docx"})
    assert resp.status_code == 429, resp.text


def test_ferramentas_reais_ponta_a_ponta(owner):
    # Música procedural -> WAV real
    track = owner.post("/api/v1/music/generate",
                       json={"style": "pop", "bars": 4}).json()["track"]
    wav = owner.get(f"/api/v1/music/tracks/{track['id']}/download")
    assert wav.status_code == 200 and wav.content[:4] == b"RIFF"

    # Office: 5 formatos reais com assinatura do formato
    magic = {"docx": b"PK", "xlsx": b"PK", "pptx": b"PK",
             "pdf": b"%PDF", "csv": None}
    for fmt, head in magic.items():
        resp = owner.post("/api/v1/office/export", json={
            "title": "Relatório", "content": "# Título\n\n| A | B |\n"
            "|---|---|\n| 1 | 2 |", "format": fmt})
        assert resp.status_code == 200, (fmt, resp.text)
        if head:
            assert resp.content.startswith(head), fmt

    # Design: cria e exporta SVG/PNG reais
    design = owner.post("/api/v1/design/designs",
                        json={"name": "Cartaz prova"}).json()
    design = design.get("design") or design
    svg = owner.get(f"/api/v1/design/designs/{design['id']}/export"
                    "?format=svg")
    assert svg.status_code == 200 and b"<svg" in svg.content
    png = owner.get(f"/api/v1/design/designs/{design['id']}/export"
                    "?format=png")
    assert png.status_code == 200
    assert png.content.startswith(b"\x89PNG")

    # Estúdio 3D: cena padrão exporta GLTF e OBJ reais
    scene = owner.get("/api/v1/studio3d/default-scene").json()["scene"]
    gltf = owner.post("/api/v1/studio3d/export",
                      json={"scene": scene, "format": "gltf"})
    assert gltf.status_code == 200 and b'"asset"' in gltf.content
    obj = owner.post("/api/v1/studio3d/export",
                     json={"scene": scene, "format": "obj"})
    assert obj.status_code == 200 and b"\nv " in obj.content

    # Pesquisa documental com fontes
    owner.post("/api/v1/artifacts", json={
        "type": "document", "name": "Contrato prova",
        "content": "O contrato de prestação foi assinado."})
    report = owner.post("/api/v1/research/report",
                        json={"query": "contrato"})
    assert report.status_code == 201, report.text
    assert report.json()["total_matches"] >= 1

    # Flow multi-etapa real (documento -> condição -> documento)
    flow = owner.post("/api/v1/flows", json={
        "name": "Fluxo prova",
        "definition": {"nodes": [
            {"type": "document", "title": "Entrada",
             "template": "Pedido: {{input}}"},
            {"type": "condition_contains", "contains": "relatório",
             "on_false": "stop"},
            {"type": "document", "title": "Saída",
             "template": "Feito: {{steps.1}}"},
        ]}}).json()
    job = owner.post(f"/api/v1/flows/{flow['id']}/run",
                     json={"input": "gerar relatório"}).json()
    done = _poll(owner, job["poll_url"])
    assert done["status"] == "completed", done

    # Biblioteca de prompts: salvar e usar
    prompt = owner.post("/api/v1/office/prompts", json={
        "title": "Resumo", "content": "Resuma em tópicos."}).json()
    prompt = prompt.get("prompt") or prompt
    used = owner.post(f"/api/v1/office/prompts/{prompt['id']}/use")
    assert used.status_code == 200

    # Notificações + preferências
    prefs = owner.put("/api/v1/notifications/preferences",
                      json={"jobs": False})
    assert prefs.status_code == 200
    assert prefs.json()["preferences"]["jobs"] is False
    assert owner.get("/api/v1/notifications").status_code == 200

    # Extensões: instalar exemplo, renderizar prompt, desativar
    manifest = owner.get("/api/v1/extensions/example").json()["manifest"]
    installed = owner.post("/api/v1/extensions", json={
        "manifest": manifest,
        "granted_permissions": manifest["permissions"]})
    assert installed.status_code == 201, installed.text
    ext = installed.json()["extension"]
    rendered = owner.post(
        f"/api/v1/extensions/{ext['id']}/prompts/resumir/render",
        json={"variables": {"texto": "texto longo de prova"}})
    assert rendered.status_code == 200, rendered.text
    assert "texto longo de prova" in rendered.text
    off = owner.patch(f"/api/v1/extensions/{ext['id']}",
                      json={"enabled": False})
    assert off.status_code == 200

    # Workspaces: criar, ativar e isolar projeto novo
    ws = owner.post("/api/v1/workspaces",
                    json={"name": "Cliente prova", "switch": True})
    assert ws.status_code == 201, ws.text
    project = owner.post("/api/v1/projects",
                         json={"name": "Projeto no workspace novo"})
    assert project.status_code in (200, 201), project.text
    active = owner.get("/api/v1/workspaces/active").json()
    assert "Cliente prova" in str(active)


def test_video_ffmpeg_real_e_midias_indisponiveis_honestas(owner):
    caps = owner.get("/api/v1/media/capabilities").json()
    if caps["video"]["available"]:
        job = owner.post("/api/v1/media/video", json={
            "title": "Vídeo prova", "format": "16:9",
            "slides": [{"caption": "Abertura", "seconds": 1},
                       {"caption": "Fim", "seconds": 1}],
        })
        assert job.status_code == 202, job.text
        done = _poll(owner, f"/api/v1/media/jobs/{job.json()['id']}")
        assert done["status"] == "completed", done
        download = owner.get(done["result"]["download_url"])
        assert download.status_code == 200
        assert b"ftyp" in download.content[:16]
    # Sem provedor local neste ambiente: 503 honesto, sem cobrar cota.
    if not caps["tts"]["available"]:
        resp = owner.post("/api/v1/media/tts", json={"text": "Olá"})
        assert resp.status_code == 503
        user = db.query_one("SELECT * FROM users ORDER BY id LIMIT 1")
        assert used_today_kind(user["id"], "media_tts") == 0
    if not caps["transcribe"]["available"]:
        resp = owner.post(
            "/api/v1/media/transcribe",
            files={"file": ("audio.wav", b"RIFFxxxxWAVE", "audio/wav")})
        assert resp.status_code == 503


def test_ia_local_cadastro_e_falha_com_reembolso(owner):
    created = owner.post("/api/v1/local-ai/endpoints", json={
        "name": "Ollama prova", "base_url": "http://127.0.0.1:9/v1",
        "default_model": "llama3.1", "make_default": True})
    assert created.status_code == 201, created.text
    endpoint = created.json()["endpoint"]
    resp = owner.post(
        f"/api/v1/local-ai/endpoints/{endpoint['id']}/chat",
        json={"messages": [{"role": "user", "content": "oi"}]})
    assert resp.status_code >= 400  # servidor local desligado: honesto
    user = db.query_one("SELECT * FROM users ORDER BY id LIMIT 1")
    assert used_today_kind(user["id"], "local_ai") == 0  # reembolsado


def test_melhoria_automatica_e_alertas_e_backup(owner, client):
    project = owner.post("/api/v1/projects",
                         json={"name": "Site fraco"}).json()
    project = project.get("project") or project
    owner.put(f"/api/v1/projects/{project['id']}/files", json={
        "path": "index.html",
        "content": "<html><body><img src='x.png'></body></html>"})
    plan_resp = owner.post(
        f"/api/v1/quality/projects/{project['id']}/improvement-plan",
        json={})
    assert plan_resp.status_code == 200, plan_resp.text
    plan = plan_resp.json()["improvement_plan"]
    assert plan["actions"], plan
    assert plan["actions"][0]["priority"] in ("alta", "média")
    assert plan["projected_score_if_all_fixed"] >= plan["current_score"]
    assert plan["next_action"] == plan["actions"][0]

    # Alertas: snapshot sintético com 5xx dispara; rota é só do OWNER.
    snapshot = {
        "counters": {
            "http_requests_total{method=GET,route=/x,status_class=2xx}": 80,
            "http_requests_total{method=GET,route=/x,status_class=5xx}": 20,
        },
        "latencies": {}, "recent_errors": [],
    }
    alerts = observability.evaluate_alerts(snapshot)
    assert alerts["healthy"] is False
    assert alerts["alerts"][0]["id"] == "error_rate_5xx"
    assert owner.get("/api/v1/admin/observability/alerts").status_code == 200

    status = owner.get("/api/v1/admin/backup/status")
    assert status.status_code == 200, status.text
    body = status.json()
    assert "key_configured" in body and "recent_backups" in body
    assert "PANDORA_BACKUP_KEY" not in status.text.replace(
        "key_configured", "")

    # Segundo usuário (não OWNER) não acessa admin/backup/alertas.
    register(client, email="outro@exemplo.com", name="Outro")
    assert client.get("/api/v1/admin/backup/status").status_code == 403
    assert client.get(
        "/api/v1/admin/observability/alerts").status_code == 403
    assert client.get("/api/v1/admin/overview").status_code == 403


def test_governor_slot_media_contabiliza(tmp_path):
    settings = make_settings(tmp_path)
    with governor.slot("media", settings.data_dir, timeout=5) as acquired:
        assert acquired is True
        assert governor.measure(settings.data_dir)["in_use"].get(
            "media", 0) >= 1
