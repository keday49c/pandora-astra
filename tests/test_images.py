"""Imagem SDXL local v0.6: job assíncrono, cota/reembolso, isolamento,
503 honesto e fila de GPU 1 por vez.

DUBLÊ ROTULADO: nestes testes `image_gen.generate_image` (o SDXL real
via processo filho) é substituído por um dublê que grava um PNG 1x1 de
teste e se identifica como "duble-teste". Em produção NÃO existe dublê:
generate_image é sempre o worker SDXL local, e sem modelo/GPU a rota
responde 503 sem gerar nada (testado abaixo sem dublê).
"""
import base64
import threading
import time

import pytest
from fastapi.testclient import TestClient

from app import db
from app import image_worker
from app.main import create_app
from app.routers import images as images_router
from app.services import image_gen
from app.services import jobs as jobs_service
from app.services.quotas import record_usage, used_today_kind
from tests.conftest import make_settings, register

# PNG 1x1 transparente — SÓ para o dublê de teste gravar um arquivo real.
_PNG_1X1 = base64.b64decode(
    "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mP8Xw8AAwMCAO+ip1sAAAAASUVORK5CYII=")


def make_client(tmp_path):
    """create_app + router de imagens.

    O stub POST /images/generate de builder.py (503 'em breve') ainda
    existe nesta frente e foi registrado antes; mover as rotas de
    imagens para a frente simula a integração do coordenador (remover
    o stub + include_router em main.py).
    """
    app = create_app(make_settings(tmp_path))
    app.include_router(images_router.router)
    routes = app.router.routes
    image_routes = [r for r in routes
                    if getattr(r, "path", "").startswith("/api/v1/images")
                    and getattr(r, "endpoint", None) is not None
                    and r.endpoint.__module__ == "app.routers.images"]
    for route in image_routes:
        routes.remove(route)
    routes[:0] = image_routes
    return TestClient(app)


@pytest.fixture()
def img_client(tmp_path):
    with make_client(tmp_path) as client:
        register(client)
        yield client


def install_double(monkeypatch, *, fail=False, gate=None, calls=None):
    """Dublê rotulado do gerador SDXL (nunca usado em produção)."""
    def fake_availability(settings):
        return {"available": True, "reason": None,
                "model": "duble-teste", "model_dir": "duble"}

    def fake_generate(settings, request, output, progress_cb):
        if calls is not None:
            calls.append(dict(request))
        progress_cb(20, "Carregando o modelo SDXL na GPU (dublê)")
        if gate is not None:
            gate.wait(timeout=10)
        if fail:
            raise RuntimeError("SDXL explodiu (dublê de teste)")
        progress_cb(90, "Gerando a imagem (passo 28/28) (dublê)")
        output.parent.mkdir(parents=True, exist_ok=True)
        output.write_bytes(_PNG_1X1)
        return {"source": "duble-teste", "model": "duble-teste",
                "seed": request["seed"], "width": request["width"],
                "height": request["height"], "load_seconds": 0.0,
                "generation_seconds": 0.0, "vram_peak_mb": 0,
                "gpu": None, "duration_seconds": 0.01,
                "size_bytes": len(_PNG_1X1)}

    monkeypatch.setattr(image_gen, "availability", fake_availability)
    monkeypatch.setattr(image_gen, "generate_image", fake_generate)


def poll(client, url, timeout=15):
    deadline = time.time() + timeout
    while time.time() < deadline:
        data = client.get(url).json()
        if data["status"] in ("completed", "failed"):
            return data
        time.sleep(0.05)
    raise AssertionError("job de imagem não terminou")


def test_503_honesto_sem_modelo_sem_cota_sem_job(img_client, monkeypatch,
                                                  tmp_path):
    # SEM dublê: modelo apontando para pasta inexistente = 503 real.
    monkeypatch.setenv("PANDORA_IMAGE_MODEL_DIR",
                       str(tmp_path / "nao-existe"))
    resp = img_client.post("/api/v1/images/generate",
                           json={"prompt": "um gato astronauta"})
    assert resp.status_code == 503
    assert "não encontrado" in resp.json()["error"]["message"]
    status = img_client.get("/api/v1/images/status").json()
    assert status["available"] is False and status["reason"]
    assert status["quota"]["used_today"] == 0
    assert img_client.get("/api/v1/images/jobs").json()["jobs"] == []
    assert db.query_all(
        "SELECT * FROM usage_ledger WHERE kind = 'image_generation'") == []


def test_fluxo_completo_duble_progresso_png_e_ledger(img_client, monkeypatch):
    calls = []
    install_double(monkeypatch, calls=calls)
    resp = img_client.post("/api/v1/images/generate", json={
        "prompt": "um gato astronauta", "negative_prompt": "borrado",
        "size": "832x1216", "seed": 42, "steps": 20})
    assert resp.status_code == 202, resp.text
    job = resp.json()
    assert job["kind"] == "image_generation"
    assert job["poll_url"].endswith(f"/images/jobs/{job['id']}")
    done = poll(img_client, job["poll_url"])
    assert done["status"] == "completed" and done["progress"] == 100
    image = done["result"]["image"]
    assert image["seed"] == 42
    assert (image["width"], image["height"]) == (832, 1216)
    assert image["negative_prompt"] == "borrado"
    assert image["source"] == "duble-teste"  # dublê rotulado, não SDXL
    # O pedido chegou ao gerador com tamanho/seed/steps pedidos.
    assert calls[0]["width"] == 832 and calls[0]["seed"] == 42
    assert calls[0]["steps"] == 20
    # Download e preview servem o PNG real gravado.
    download = img_client.get(image["download_url"])
    assert download.status_code == 200
    assert download.headers["content-type"] == "image/png"
    assert "attachment" in download.headers["content-disposition"]
    assert download.content[:8] == b"\x89PNG\r\n\x1a\n"
    inline = img_client.get(image["file_url"])
    assert inline.status_code == 200 and inline.content == download.content
    # Ledger: 1 reserva contada, detalhe registrado, cota no status.
    user = db.query_one("SELECT * FROM users")
    assert used_today_kind(user["id"], "image_generation") == 1
    detail = db.query_all(
        "SELECT * FROM usage_ledger WHERE kind = 'image_generation_detail'")
    assert len(detail) == 1
    status = img_client.get("/api/v1/images/status").json()
    assert status["available"] is True
    assert status["quota"] == {"daily_limit": 1000, "used_today": 1,
                               "remaining_today": 999, "plan_id": "business"}  # OWNER
    jobs = img_client.get("/api/v1/images/jobs").json()["jobs"]
    assert [j["id"] for j in jobs] == [job["id"]]


def test_sse_emite_ate_concluir(img_client, monkeypatch):
    install_double(monkeypatch)
    job = img_client.post("/api/v1/images/generate",
                          json={"prompt": "montanha ao entardecer"}).json()
    with img_client.stream("GET", job["stream_url"]) as stream:
        assert stream.status_code == 200
        body = "".join(stream.iter_text())
    assert "event: job" in body and '"status": "completed"' in body


def test_falha_reembolsa_cota_uma_vez_e_sem_png(img_client, monkeypatch):
    install_double(monkeypatch, fail=True)
    job = img_client.post("/api/v1/images/generate",
                          json={"prompt": "imagem que vai falhar"}).json()
    done = poll(img_client, job["poll_url"])
    assert done["status"] == "failed" and "dublê" in done["error"]
    user = db.query_one("SELECT * FROM users")
    assert used_today_kind(user["id"], "image_generation") == 0
    refunds = db.query_all(
        "SELECT * FROM usage_ledger"
        " WHERE kind = 'image_generation_refund'")
    assert len(refunds) == 1
    assert img_client.get(
        f"/api/v1/images/jobs/{job['id']}/download.png").status_code == 409


def test_cota_diaria_por_plano_429(img_client, monkeypatch):
    install_double(monkeypatch)
    monkeypatch.setenv("PANDORA_IMAGE_DAILY_LIMIT", "1")
    first = img_client.post("/api/v1/images/generate",
                            json={"prompt": "primeira imagem"})
    assert first.status_code == 202
    poll(img_client, first.json()["poll_url"])
    second = img_client.post("/api/v1/images/generate",
                             json={"prompt": "segunda imagem"})
    assert second.status_code == 429
    assert "Cota diária de imagens" in second.json()["error"]["message"]


def test_isolamento_entre_usuarios(tmp_path, monkeypatch):
    install_double(monkeypatch)
    with make_client(tmp_path) as a:
        register(a, "a@exemplo.com", "A")
        job = a.post("/api/v1/images/generate",
                     json={"prompt": "imagem privada do A"}).json()
        done = poll(a, job["poll_url"])
        with TestClient(a.app) as b:
            register(b, "b@exemplo.com", "B")
            assert b.get(job["poll_url"]).status_code == 404
            assert b.get(job["stream_url"]).status_code == 404
            assert b.get(done["result"]["image"]
                         ["download_url"]).status_code == 404
            assert b.get("/api/v1/images/jobs").json()["jobs"] == []


def test_validacao_tamanho_e_prompt(img_client, monkeypatch):
    install_double(monkeypatch)
    assert img_client.post("/api/v1/images/generate", json={
        "prompt": "x", "size": "999x999"}).status_code == 422
    assert img_client.post("/api/v1/images/generate", json={
        "prompt": "x", "width": 1000}).status_code == 422  # sem height
    assert img_client.post("/api/v1/images/generate", json={
        "prompt": "   "}).status_code == 422
    assert img_client.post("/api/v1/images/generate", json={
        "prompt": "x", "width": 1536, "height": 1536}).status_code == 422


def test_fila_gpu_um_por_vez(img_client, monkeypatch):
    gate = threading.Event()
    active = {"now": 0, "max": 0}
    lock = threading.Lock()

    def fake_availability(settings):
        return {"available": True, "reason": None, "model": "duble",
                "model_dir": "duble"}

    def fake_generate(settings, request, output, progress_cb):
        with lock:
            active["now"] += 1
            active["max"] = max(active["max"], active["now"])
        try:
            gate.wait(timeout=10)
            output.parent.mkdir(parents=True, exist_ok=True)
            output.write_bytes(_PNG_1X1)
            return {"source": "duble-teste", "model": "duble-teste",
                    "seed": request["seed"], "width": request["width"],
                    "height": request["height"], "load_seconds": 0,
                    "generation_seconds": 0, "vram_peak_mb": 0,
                    "gpu": None, "duration_seconds": 0,
                    "size_bytes": len(_PNG_1X1)}
        finally:
            with lock:
                active["now"] -= 1

    monkeypatch.setattr(image_gen, "availability", fake_availability)
    monkeypatch.setattr(image_gen, "generate_image", fake_generate)
    monkeypatch.setenv("PANDORA_IMAGE_DAILY_LIMIT", "5")
    first = img_client.post("/api/v1/images/generate",
                            json={"prompt": "primeira da fila"}).json()
    second = img_client.post("/api/v1/images/generate",
                             json={"prompt": "segunda da fila"}).json()
    time.sleep(0.4)  # primeira ocupa a GPU (dublê), segunda espera
    waiting = img_client.get(second["poll_url"]).json()
    assert waiting["status"] == "queued" and waiting["progress"] == 0
    assert waiting["queue_position"] == 2
    gate.set()
    assert poll(img_client, first["poll_url"])["status"] == "completed"
    assert poll(img_client, second["poll_url"])["status"] == "completed"
    assert active["max"] == 1  # nunca 2 gerações ao mesmo tempo


def test_resume_orfao_running_reembolsa(img_client, monkeypatch, tmp_path):
    install_double(monkeypatch)
    user = db.query_one("SELECT * FROM users")
    ws = db.query_one("SELECT id FROM workspaces")["id"]
    orphan = jobs_service.create_job(
        user["id"], ws, "image_generation", status="running",
        payload={"user_id": user["id"], "workspace_id": ws,
                 "prompt": "órfã", "width": 1024, "height": 1024,
                 "seed": 1})
    record_usage(user["id"], ws, "image_generation", 1, {"job_id": orphan})
    settings = make_settings(tmp_path)
    outcome = image_gen.resume_pending_image_jobs(settings)
    assert outcome == {"resumed": 0, "refunded": 1}
    row = db.query_one("SELECT * FROM jobs WHERE id = ?", (orphan,))
    assert row["status"] == "failed" and "reinício" in row["error"]
    assert used_today_kind(user["id"], "image_generation") == 0


def test_worker_valida_pedido_sem_torch(tmp_path):
    model = tmp_path / "modelo"
    model.mkdir()
    ok = image_worker.validate_request({
        "prompt": "gato", "width": 1024, "height": 1024, "seed": 7,
        "model_dir": str(model)})
    assert ok["steps"] == 28 and ok["seed"] == 7
    with pytest.raises(ValueError):
        image_worker.validate_request({
            "prompt": "gato", "width": 1001, "height": 1024, "seed": 7,
            "model_dir": str(model)})
    with pytest.raises(ValueError):  # seed é do pai, sempre registrado
        image_worker.validate_request({
            "prompt": "gato", "model_dir": str(model)})
    with pytest.raises(ValueError):
        image_worker.validate_request({
            "prompt": "gato", "seed": 1,
            "model_dir": str(tmp_path / "nada")})
