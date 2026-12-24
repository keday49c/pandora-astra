"""Capa de jogo na GPU A10: criação de jogo 2D/3D no Builder gera
assets/capa.png via SDXL local (image_gen.generate_image), com cota de
imagem do plano, fila única da GPU, progresso 82-88 e fallback
procedural honesto (GPU indisponível/ocupada, cota estourada, falha)
sem travar o job e sem cobrar a cota de imagem.

DUBLÊ ROTULADO: `image_gen.generate_image` (o SDXL real via processo
filho) é substituído por um dublê que grava um PNG 1x1 de teste e se
identifica como "duble-teste" (source/model). Em produção NÃO existe
dublê: sem modelo/GPU a capa cai para o fallback procedural e o jogo é
entregue do mesmo jeito (testado abaixo sem dublê de geração).
"""
import base64
import io
import json
import zipfile

from app import db
from app.services import builder as builder_service
from app.services import executable as executable_service
from app.services import image_gen
from app.services.quotas import record_usage, storage_used_bytes, used_today_kind
from tests.conftest import make_settings, register
from tests.test_builder import wait_job

# PNG 1x1 transparente — SÓ para o dublê de teste gravar um arquivo real.
_PNG_1X1 = base64.b64decode(
    "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mP8Xw8AAwMCAO+ip1sAAAAASUVORK5CYII=")


def install_double(monkeypatch, *, fail=False, calls=None):
    """Dublê rotulado do gerador SDXL (nunca usado em produção)."""
    def fake_availability(settings):
        return {"available": True, "reason": None,
                "model": "duble-teste", "model_dir": "duble"}

    def fake_generate(settings, request, output, progress_cb):
        if calls is not None:
            calls.append(dict(request))
        progress_cb(20, "Carregando o modelo SDXL na GPU (dublê)")
        progress_cb(57, "Gerando a imagem (passo 14/28) (dublê)")
        if fail:
            raise RuntimeError("SDXL explodiu (dublê de teste)")
        progress_cb(90, "Gerando a imagem (passo 28/28) (dublê)")
        output.parent.mkdir(parents=True, exist_ok=True)
        output.write_bytes(_PNG_1X1)
        return {"source": "duble-teste", "model": "duble-teste",
                "seed": request["seed"], "width": request["width"],
                "height": request["height"], "load_seconds": 0.0,
                "generation_seconds": 0.0, "vram_peak_mb": 123,
                "gpu": None, "duration_seconds": 0.01,
                "size_bytes": len(_PNG_1X1)}

    monkeypatch.setattr(image_gen, "availability", fake_availability)
    monkeypatch.setattr(image_gen, "generate_image", fake_generate)


def _user_workspace():
    user = db.query_one("SELECT * FROM users")
    ws = db.query_one("SELECT id FROM workspaces")["id"]
    return user, ws


def test_capa_gpu_sucesso_jogo_2d(owner, monkeypatch, tmp_path):
    calls = []
    install_double(monkeypatch, calls=calls)
    data = wait_job(owner, owner.post("/api/v1/builder/generate", json={
        "kind": "game", "prompt": "jogo de coletar estrelas no espaço",
        "name": "Estrelas"}))

    # Pedido à GPU: capa 1216x832 conforme prompt/gênero.
    assert len(calls) == 1
    assert (calls[0]["width"], calls[0]["height"]) == (1216, 832)
    assert "cover art" in calls[0]["prompt"]
    assert "space adventure" in calls[0]["prompt"]  # gênero detectado
    assert "estrelas no espaço" in calls[0]["prompt"]
    assert "text" in calls[0]["negative_prompt"]

    # Outcome: gpu_asset completo (dublê rotulado, não SDXL).
    gpu = data["gpu_asset"]
    assert gpu["status"] == "generated"
    assert gpu["source"] == "duble-teste"
    assert gpu["model"] == "duble-teste"
    assert gpu["vram_peak_mb"] == 123
    assert gpu["duration_seconds"] == 0.01
    assert gpu["path"] == "assets/capa.png"
    assert gpu["size_bytes"] == len(_PNG_1X1)

    # Arquivo binário no projeto, com storage_path e size contando.
    paths = {f["path"] for f in data["files"]}
    assert "assets/capa.png" in paths
    pid = data["project"]["id"]
    row = db.query_one(
        "SELECT * FROM project_files WHERE project_id = ?"
        " AND path = 'assets/capa.png'", (pid,))
    assert row["content"] is None and row["storage_path"]
    assert row["size_bytes"] == len(_PNG_1X1)
    user, _ = _user_workspace()
    assert storage_used_bytes(user["id"]) >= len(_PNG_1X1)

    # Preview: overlay clicável no index + PNG servido como imagem.
    preview = owner.get(data["preview_url"])
    assert 'id="pandora-capa-overlay"' in preview.text
    assert "Clique para jogar" in preview.text
    assert 'src="assets/capa.png"' in preview.text
    cover = owner.get(data["preview_url"] + "assets/capa.png")
    assert cover.status_code == 200
    assert cover.headers["content-type"] == "image/png"
    assert cover.content == _PNG_1X1

    # ZIP e executável incluem o binário (storage_path).
    zip_resp = owner.get(data["download_url"])
    with zipfile.ZipFile(io.BytesIO(zip_resp.content)) as archive:
        assert archive.read("assets/capa.png") == _PNG_1X1
        assert "assets/capa.png" in archive.read("index.html").decode()
    collected = dict(executable_service.collect_project_files(
        make_settings(tmp_path), pid))
    assert collected["assets/capa.png"] == _PNG_1X1

    # Checkpoint também inclui o binário no manifesto.
    checkpoint = owner.post(f"/api/v1/projects/{pid}/checkpoints",
                            json={"name": "com capa"})
    assert checkpoint.status_code == 201, checkpoint.text
    detail = owner.get(
        f"/api/v1/projects/{pid}/checkpoints/"
        f"{checkpoint.json()['checkpoint']['id']}").json()["checkpoint"]
    assert "assets/capa.png" in {f["path"] for f in detail["files"]}

    # Cotas: 1 geração do Builder + 1 imagem; ledger detail da capa.
    assert used_today_kind(user["id"], "builder_generation") == 1
    assert used_today_kind(user["id"], "image_generation") == 1
    details = db.query_all(
        "SELECT * FROM usage_ledger"
        " WHERE kind = 'image_generation_detail'")
    assert len(details) == 1
    meta = json.loads(details[0]["metadata"])
    assert meta["source"] == "builder_game_cover"
    assert meta["gpu_asset"]["status"] == "generated"
    assert meta["project_id"] == pid


def test_capa_gpu_sucesso_jogo_3d_template(owner, monkeypatch):
    install_double(monkeypatch)
    data = wait_job(owner, owner.post("/api/v1/builder/generate", json={
        "kind": "game3d", "prompt": "jogo 3D de corrida na cidade neon",
        "name": "Cidade Neon"}))
    assert data["gpu_asset"]["status"] == "generated"
    preview = owner.get(data["preview_url"]).text
    # Overlay injetado também no template 3D, sem quebrar a tela inicial.
    assert 'id="pandora-capa-overlay"' in preview
    assert 'id="btn-start"' in preview
    assert "assets/capa.png" in preview


def test_fallback_gpu_indisponivel_nao_trava_nem_cobra(
        owner, monkeypatch, tmp_path):
    # SEM dublê de geração: modelo apontando p/ pasta inexistente.
    monkeypatch.setenv("PANDORA_IMAGE_MODEL_DIR",
                       str(tmp_path / "nao-existe"))
    data = wait_job(owner, owner.post("/api/v1/builder/generate", json={
        "kind": "game", "prompt": "jogo de plataforma na floresta",
        "name": "Floresta"}))
    gpu = data["gpu_asset"]
    assert gpu["status"] == "fallback"
    assert gpu["reason_code"] == "gpu_unavailable"
    assert "procedural" in gpu["reason"]
    paths = {f["path"] for f in data["files"]}
    assert "assets/capa.png" not in paths
    preview = owner.get(data["preview_url"]).text
    assert "pandora-capa-overlay" not in preview
    assert "assets/capa.png" not in preview  # sem referência quebrada
    user, _ = _user_workspace()
    assert used_today_kind(user["id"], "builder_generation") == 1
    assert used_today_kind(user["id"], "image_generation") == 0
    assert db.query_all(
        "SELECT * FROM usage_ledger"
        " WHERE kind = 'image_generation_refund'") == []


def test_fallback_cota_imagem_estourada_nao_trava(owner, monkeypatch):
    calls = []
    install_double(monkeypatch, calls=calls)
    # Usuário comum Free (OWNER tem cota Business desde 2026-12-24).
    owner.post("/api/v1/auth/logout")
    register(owner, email="comum@exemplo.com", name="Comum")
    user = db.query_one("SELECT * FROM users WHERE email=?",
                        ("comum@exemplo.com",))
    ws = db.query_one("SELECT id FROM workspaces WHERE owner_id=?",
                      (user["id"],))["id"]
    # Free = 2 imagens/dia: estoura a cota antes de criar o jogo.
    record_usage(user["id"], ws, "image_generation", 1, {})
    record_usage(user["id"], ws, "image_generation", 1, {})
    data = wait_job(owner, owner.post("/api/v1/builder/generate", json={
        "kind": "game3d", "prompt": "jogo 3D de exploração no oceano",
        "name": "Oceano"}))
    gpu = data["gpu_asset"]
    assert gpu["status"] == "fallback"
    assert gpu["reason_code"] == "image_quota"
    assert "Cota diária de imagens" in gpu["reason"]
    assert calls == []  # nem chamou a GPU
    assert "assets/capa.png" not in {f["path"] for f in data["files"]}
    # Jogo entregue e cota de imagem intacta (sem cobrança nova).
    assert used_today_kind(user["id"], "builder_generation") == 1
    assert used_today_kind(user["id"], "image_generation") == 2
    assert db.query_all(
        "SELECT * FROM usage_ledger"
        " WHERE kind = 'image_generation_refund'") == []


def test_fallback_falha_gpu_reembolsa_cota_imagem(owner, monkeypatch):
    install_double(monkeypatch, fail=True)
    data = wait_job(owner, owner.post("/api/v1/builder/generate", json={
        "kind": "game", "prompt": "jogo de arena e combate",
        "name": "Arena"}))
    gpu = data["gpu_asset"]
    assert gpu["status"] == "fallback"
    assert gpu["reason_code"] == "generation_failed"
    assert "dublê" in gpu["reason"]
    user, _ = _user_workspace()
    assert used_today_kind(user["id"], "builder_generation") == 1
    assert used_today_kind(user["id"], "image_generation") == 0
    refunds = db.query_all(
        "SELECT * FROM usage_ledger"
        " WHERE kind = 'image_generation_refund'")
    assert len(refunds) == 1


def test_fallback_gpu_ocupada_nao_trava_nem_cobra(owner, monkeypatch):
    install_double(monkeypatch)
    monkeypatch.setenv("PANDORA_IMAGE_GPU_WAIT_SECONDS", "0")
    # Ocupa a fila única da GPU (mesmo semáforo do job de imagem).
    assert image_gen._gpu_semaphore.acquire(timeout=1)
    try:
        data = wait_job(owner, owner.post("/api/v1/builder/generate", json={
            "kind": "game", "prompt": "jogo de futebol no estádio",
            "name": "Futebol"}))
    finally:
        image_gen._gpu_semaphore.release()
    gpu = data["gpu_asset"]
    assert gpu["status"] == "fallback"
    assert gpu["reason_code"] == "gpu_busy"
    user, _ = _user_workspace()
    assert used_today_kind(user["id"], "image_generation") == 0


def test_site_nao_gera_capa_nem_cobra_imagem(owner, monkeypatch):
    calls = []
    install_double(monkeypatch, calls=calls)
    data = wait_job(owner, owner.post("/api/v1/builder/generate", json={
        "kind": "site", "prompt": "site para uma padaria artesanal"}))
    assert calls == []
    assert data["gpu_asset"] is None
    user, _ = _user_workspace()
    assert used_today_kind(user["id"], "image_generation") == 0


def test_progresso_capa_faixa_82_88_com_steps(owner, monkeypatch, tmp_path):
    install_double(monkeypatch)
    user, ws = _user_workspace()
    events = []
    gpu, tmp = builder_service.attempt_game_cover(
        make_settings(tmp_path), user, ws, 999, "game",
        "jogo de dragão no castelo medieval", "Reino",
        text_total_bytes=1000,
        progress_cb=lambda p, s: events.append((p, s)))
    try:
        assert gpu["status"] == "generated" and tmp is not None
        assert events[0] == (82, "Gerando capa na GPU A10")
        assert all(82 <= p <= 88 for p, _ in events)
        stages = [s for _, s in events]
        assert any("passo 14/28" in s for s in stages)
        assert any("passo 28/28" in s for s in stages)
        assert events[-1] == (88, "Capa gerada na GPU A10")
        # Progresso monotônico dentro da faixa.
        assert [p for p, _ in events] == sorted(p for p, _ in events)
    finally:
        if tmp is not None:
            tmp.unlink(missing_ok=True)


def test_overlay_nao_duplica_se_ia_ja_referencia_capa():
    files = [
        {"path": "index.html",
         "content": '<html><body><img src="assets/capa.png">'
                    "<canvas></canvas></body></html>"},
        {"path": "README.md", "content": "# Jogo\n"},
    ]
    out = builder_service.inject_cover_overlay(files, "Jogo")
    assert out[0]["content"] == files[0]["content"]
    assert "pandora-capa-overlay" not in out[0]["content"]


def test_overlay_injetado_uma_vez_e_idempotente():
    files = builder_service.template_files(
        "game", "jogo de coletar moedas", "Moedas")
    once = builder_service.inject_cover_overlay(files, "Moedas")
    twice = builder_service.inject_cover_overlay(once, "Moedas")
    index = next(f for f in twice if f["path"] == "index.html")
    assert index["content"].count('id="pandora-capa-overlay"') == 1
    assert "Clique para jogar" in index["content"]
