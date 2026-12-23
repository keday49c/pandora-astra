"""Testes do kind game3d: template Three.js jogável (fallback rotulado),
spec da geração via IA, capability game_3d e fluxo ponta a ponta
(job assíncrono/cota/ledger genéricos por kind).

Sem IA configurada, a geração é o template 3D ROTULADO. O caminho de IA
usa dublê rotulado substituindo complete_chat SOMENTE aqui.
"""
import asyncio
import json
import re
import shutil
import subprocess
import time

from app.services import ai as ai_service
from app.services import builder as builder_service
from tests.conftest import make_settings

PROMPT = "jogo 3D de arena no espaço coletando cristais e fugindo de drones"


def _files_by_path(files):
    return {f["path"]: f["content"] for f in files}


def _template(prompt=PROMPT, name="Arena Estelar"):
    return _files_by_path(builder_service.validate_generated_files(
        builder_service.template_files("game3d", prompt, name)))


# ---------------------------------------------------------------- template

def test_game3d_em_kinds_e_label():
    assert "game3d" in builder_service.KINDS
    assert builder_service._KIND_LABEL["game3d"] == "jogo 3D"


def test_template_game3d_arquivos_e_importmap_three():
    files = _template()
    assert set(files) == {"index.html", "styles.css", "game3d.js", "README.md"}
    index = files["index.html"]
    assert "Arena Estelar" in index
    assert '<script type="importmap">' in index
    assert builder_service.THREE_IMPORTMAP in index
    assert "cdn.jsdelivr.net/npm/three@0.160.0/build/three.module.js" in index
    assert '<script type="module" src="game3d.js"></script>' in index
    assert 'href="styles.css"' in index
    # HUD + telas de início/fim/pausa + controles de toque + som.
    for marker in ('id="hud"', 'id="hud-score"', 'id="hud-crystals"',
                   'id="hud-time"', 'id="hud-lives"', 'id="start-screen"',
                   'id="end-screen"', 'id="btn-start"', 'id="btn-restart"',
                   'id="joystick"', 'id="btn-jump"', 'id="btn-sound"',
                   'id="btn-pause"'):
        assert marker in index, marker
    # Fallback honesto e rotulado (rodapé + README).
    assert "template estruturado 3D" in index
    assert "IA indisponível" in index
    assert "template estruturado" in files["README.md"]
    assert "Arena Estelar" in files["README.md"]


def test_template_game3d_js_cena_controles_e_som():
    js = _template()["game3d.js"]
    for marker in (
            'import * as THREE from "three"',
            "WebGLRenderer", "PerspectiveCamera", "HemisphereLight",
            "DirectionalLight", "castShadow", "requestAnimationFrame",
            "CapsuleGeometry", "OctahedronGeometry", "PolarGridHelper",
            # controles: teclado, mouse (arrastar/zoom) e toque
            "keydown", '"w"', "arrowup", "pointerdown", "pointermove",
            "wheel", "joystick", "btn-jump",
            # jogo: objetivo/pontos/vidas/tempo/fim/reiniciar
            "score", "lives", "timeLeft", "endGame", "startGame",
            "resetGame", "spawnCrystals", "spawnDrones",
            # som opcional WebAudio
            "AudioContext", "createOscillator", "soundOn"):
        assert marker in js, marker
    css = _template()["styles.css"]
    for marker in ("#hud", ".overlay", "#joystick", "#btn-jump"):
        assert marker in css, marker


def test_template_game3d_sem_assets_externos_alem_da_cdn():
    files = _template()
    urls = set(re.findall(r"https?://[^\s\"'<>]+", "\n".join(files.values())))
    assert urls == {
        "https://cdn.jsdelivr.net/npm/three@0.160.0/build/three.module.js",
        "https://cdn.jsdelivr.net/npm/three@0.160.0/examples/jsm/",
    }
    joined = "\n".join(files.values()).lower()
    for forbidden in ("<img", "url(http", "@import", ".png", ".jpg",
                      ".mp3", ".gltf", ".glb", "fonts.g"):
        assert forbidden not in joined, forbidden


def test_template_game3d_personaliza_titulo_cor_e_tema():
    files = _template(prompt="jogo 3D de exploração numa floresta mágica",
                      name="Floresta Viva")
    assert "Floresta Viva" in files["index.html"]
    assert "sementes de luz" in files["index.html"]  # objetivo pelo prompt
    assert "sementes de luz" in files["game3d.js"]
    accent = builder_service._accent(
        "jogo 3D de exploração numa floresta mágica")
    assert accent in files["styles.css"]
    assert accent in files["game3d.js"]
    # Outro pedido -> outro tema/objetivo.
    corrida = _template(prompt="jogo 3D de corrida de carros velozes",
                        name="Turbo")
    assert "anéis de energia" in corrida["index.html"]


def test_template_game3d_js_valido_no_node(tmp_path):
    node = shutil.which("node")
    if not node:
        import pytest
        pytest.skip("node não disponível neste ambiente")
    target = tmp_path / "game3d.mjs"
    target.write_text(_template()["game3d.js"], encoding="utf-8")
    result = subprocess.run([node, "--check", str(target)],
                            capture_output=True, text=True, timeout=30)
    assert result.returncode == 0, result.stderr


# ---------------------------------------------------------------- geração

def test_generate_game3d_sem_ia_cai_no_template_rotulado(tmp_path):
    settings = make_settings(tmp_path)  # sem IA configurada
    result = asyncio.run(builder_service.generate(
        settings, "game3d", PROMPT, "Arena Estelar"))
    assert result["source"] == "template_fallback"
    assert result["fallback_reason"]
    assert result["name"] == "Arena Estelar"
    paths = {f["path"] for f in result["files"]}
    assert paths == {"index.html", "styles.css", "game3d.js", "README.md"}


def test_generate_game3d_via_ia_spec_three_e_genero(tmp_path, monkeypatch):
    capture = {}

    async def fake_complete(settings, history, *, mode="balanced", reasoning_effort=None):
        capture["system"] = history[0]["content"]
        capture["user"] = history[1]["content"]
        return json.dumps({
            "name": "Corrida IA",
            "files": [
                {"path": "index.html", "content":
                 '<script type="importmap">'
                 + builder_service.THREE_IMPORTMAP
                 + '</script><script type="module" src="game3d.js"></script>'},
                {"path": "styles.css", "content": "body{margin:0}"},
                {"path": "game3d.js", "content":
                 'import * as THREE from "three";\n'
                 "const r = new THREE.WebGLRenderer();"},
                {"path": "README.md", "content": "# Corrida IA"},
            ]}), {"input_tokens": 10, "output_tokens": 20, "total_tokens": 30}

    monkeypatch.setattr(ai_service, "complete_chat", fake_complete)
    settings = make_settings(
        tmp_path, azure_endpoint="https://exemplo.openai.azure.com",
        azure_deployment="gpt-6.3-astra", azure_api_key="chave-teste")
    result = asyncio.run(builder_service.generate(
        settings, "game3d", "jogo 3D de corrida de carros"))
    assert result["source"] == "ai"
    system = capture["system"]
    for marker in ("game3d.js", "Three.js", "WebGLRenderer", "importmap",
                   "cdn.jsdelivr.net/npm/three@0.160.0", "HUD",
                   "WASD", "joystick", "WebAudio", "corrida", "plataforma",
                   "arena/tiro", "exploração", "procedurais"):
        assert marker in system, marker
    assert "jogo 3D" in capture["user"]


def test_generate_game3d_ia_sem_three_cai_no_template(tmp_path, monkeypatch):
    async def fake_complete(settings, history, *, mode="balanced", reasoning_effort=None):
        return json.dumps({
            "name": "Falso 3D",
            "files": [
                {"path": "index.html", "content": "<h1>oi</h1>"},
                {"path": "README.md", "content": "# oi"},
            ]}), None

    monkeypatch.setattr(ai_service, "complete_chat", fake_complete)
    settings = make_settings(
        tmp_path, azure_endpoint="https://exemplo.openai.azure.com",
        azure_deployment="gpt-6.3-astra", azure_api_key="chave-teste")
    result = asyncio.run(builder_service.generate(
        settings, "game3d", PROMPT))
    assert result["source"] == "template_fallback"
    assert "Three.js" in result["fallback_reason"]
    assert "WebGLRenderer" in _files_by_path(result["files"])["game3d.js"]


# ------------------------------------------------------- capability + fluxo

def _wait_job(client, resp, timeout=30):
    assert resp.status_code == 202, resp.text
    job = resp.json()
    deadline = time.time() + timeout
    while time.time() < deadline:
        data = client.get(job["poll_url"]).json()
        if data["status"] == "completed":
            return data["result"]
        assert data["status"] != "failed", data
        time.sleep(0.05)
    raise AssertionError("job não concluiu no prazo")


def test_capability_game_3d_disponivel(owner):
    data = owner.get("/api/v1/capabilities").json()
    caps = {c["id"]: c for c in data["capabilities"]}
    assert caps["game_3d"]["status"] == "available"
    assert caps["game_3d"]["kind"] == "game3d"
    assert caps["game_3d"]["endpoint"] == "/api/v1/builder/generate"
    assert "Three.js" in caps["game_3d"]["description"]


def test_gerar_game3d_ponta_a_ponta_preview(owner):
    data = _wait_job(owner, owner.post("/api/v1/builder/generate", json={
        "kind": "game3d", "prompt": PROMPT, "name": "Arena Estelar"}))
    assert data["kind"] == "game3d"
    assert data["project"]["kind"] == "game3d"
    assert data["generation"]["source"] == "template_fallback"
    paths = {f["path"] for f in data["files"]}
    assert {"index.html", "styles.css", "game3d.js", "README.md"} <= paths

    preview = owner.get(data["preview_url"])
    assert preview.status_code == 200
    assert "Arena Estelar" in preview.text
    assert "three@0.160.0" in preview.text
    csp = preview.headers["content-security-policy"]
    assert "sandbox" in csp and "allow-same-origin" not in csp
    js = owner.get(data["preview_url"] + "game3d.js")
    assert js.status_code == 200
    assert "WebGLRenderer" in js.text
    # Kind inválido continua recusado.
    assert owner.post("/api/v1/builder/generate", json={
        "kind": "game4d", "prompt": "jogo impossível"}).status_code == 422
