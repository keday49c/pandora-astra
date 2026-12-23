"""Builder assíncrono v0.4.1: 202 + progresso, SSE, reembolso em falha,
isolamento de job e recuperação de job órfão após restart."""
import time

from fastapi.testclient import TestClient

from app import db
from app.main import create_app
from app.routers import builder as builder_router
from app.services import builder as builder_service
from tests.conftest import make_settings, register
from tests.test_builder import wait_job


def _poll(client, url, timeout=30):
    deadline = time.time() + timeout
    while time.time() < deadline:
        data = client.get(url).json()
        if data["status"] in ("completed", "failed"):
            return data
        time.sleep(0.05)
    raise AssertionError("job não terminou")


def test_job_progresso_resultado_persistido_e_lista(owner):
    resp = owner.post("/api/v1/builder/generate", json={
        "kind": "site", "prompt": "site para uma clínica veterinária"})
    assert resp.status_code == 202
    job = resp.json()
    assert job["progress"] in (0, 10, 20)
    assert job["stage"]
    done = _poll(owner, job["poll_url"])
    assert done["status"] == "completed"
    assert done["progress"] == 100 and done["stage"] == "Concluído"
    assert done["result"]["project"]["id"]
    assert done["project_id"] == done["result"]["project"]["id"]
    jobs = owner.get("/api/v1/builder/jobs").json()["jobs"]
    assert jobs and jobs[0]["id"] == job["id"]
    caps = owner.get("/api/v1/capabilities").json()
    assert caps["quotas"]["builder_generations_today"] == 1


def test_job_sse_emite_ate_concluir(owner):
    resp = owner.post("/api/v1/builder/generate", json={
        "kind": "document", "prompt": "ata de reunião semanal da equipe"})
    job = resp.json()
    with owner.stream("GET", job["stream_url"]) as stream:
        assert stream.status_code == 200
        assert "text/event-stream" in stream.headers["content-type"]
        body = "".join(stream.iter_text())
    assert "event: job" in body
    assert '"status": "completed"' in body
    assert '"progress": 100' in body


def test_falha_reembolsa_cota_uma_vez(owner, monkeypatch):
    async def boom(settings, kind, prompt, name="", current_files=None):
        raise RuntimeError("provedor explodiu (teste)")

    monkeypatch.setattr(builder_service, "generate", boom)
    resp = owner.post("/api/v1/builder/generate", json={
        "kind": "site", "prompt": "site que vai falhar no teste"})
    done = _poll(owner, resp.json()["poll_url"])
    assert done["status"] == "failed"
    assert "provedor explodiu" in done["error"]
    caps = owner.get("/api/v1/capabilities").json()
    assert caps["quotas"]["builder_generations_today"] == 0  # reembolsado
    refunds = db.query_all(
        "SELECT * FROM usage_ledger WHERE kind = 'builder_generation_refund'")
    assert len(refunds) == 1


def test_job_isolamento_entre_usuarios(tmp_path):
    app = create_app(make_settings(tmp_path))
    a, b = TestClient(app), TestClient(app)
    register(a, "a@exemplo.com", "A")
    register(b, "b@exemplo.com", "B")
    resp = a.post("/api/v1/builder/generate", json={
        "kind": "site", "prompt": "site privado do A"})
    job = resp.json()
    assert b.get(job["poll_url"]).status_code == 404
    assert b.get(job["stream_url"]).status_code == 404
    assert wait_job(a, resp)["project"]["id"]


def test_resume_orfao_running_reembolsa_e_queued_retoma(tmp_path):
    settings = make_settings(tmp_path)
    with TestClient(create_app(settings)) as client:
        register(client)
        user = db.query_one("SELECT * FROM users")
        from app.services import jobs as jobs_service
        from app.services.quotas import record_usage, used_today_kind
        ws = db.query_one("SELECT id FROM workspaces")["id"]
        orphan = jobs_service.create_job(
            user["id"], ws, "builder_generate", status="running",
            payload={"user_id": user["id"], "workspace_id": ws,
                     "kind": "site", "prompt": "órfão", "name": "",
                     "project_id": None, "conversation_id": None})
        record_usage(user["id"], ws, "builder_generation", 1,
                     {"job_id": orphan})
        queued = jobs_service.create_job(
            user["id"], ws, "builder_generate", status="queued",
            payload={"user_id": user["id"], "workspace_id": ws,
                     "kind": "document", "prompt": "documento retomado",
                     "name": "", "project_id": None,
                     "conversation_id": None})
        record_usage(user["id"], ws, "builder_generation", 1,
                     {"job_id": queued})
        outcome = builder_router.resume_pending_jobs(settings)
        assert outcome == {"resumed": 1, "refunded": 1}
        row = db.query_one("SELECT * FROM jobs WHERE id = ?", (orphan,))
        assert row["status"] == "failed" and "reinício" in row["error"]
        done = _poll(client, f"/api/v1/builder/jobs/{queued}")
        assert done["status"] == "completed"
        # 2 reservas - 1 reembolso = 1 geração contada.
        assert used_today_kind(user["id"], "builder_generation") == 1


def test_builder_ia_truncada_retenta_enxuto(tmp_path, monkeypatch):
    import json as _json
    from tests.test_builder import _ai_client
    calls = {"n": 0}

    async def fake_complete(settings, history, *, mode="balanced", reasoning_effort=None):
        calls["n"] += 1
        assert mode == "ultra"
        if calls["n"] == 1:
            return '{"name": "X", "files": [{"path": "index.html", "content": "<h1>sem fechar', None
        assert "cortada" in history[1]["content"]
        return _json.dumps({"name": "Loja Enxuta", "files": [
            {"path": "index.html", "content": "<h1>Loja Enxuta</h1>"},
            {"path": "README.md", "content": "# Loja"}]}), {
            "input_tokens": 5, "output_tokens": 9, "total_tokens": 14}

    client = _ai_client(tmp_path, monkeypatch, fake_complete)
    data = wait_job(client, client.post("/api/v1/builder/generate", json={
        "kind": "site", "prompt": "loja enxuta de teste"}))
    assert calls["n"] == 2
    assert data["generation"]["source"] == "ai"
