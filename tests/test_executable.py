"""Build de executável: serviço (shell/ícone/toolchain honesta) + rotas
(job assíncrono, cota+reembolso, download isolado, arquivo individual).

Em dev (Linux) não há toolchain Windows/Android: os testes de rota usam
o dublê rotulado BUILDER_OVERRIDE; sem dublê, esperamos 501/503 honestos
e NENHUMA cobrança de cota. O build real é provado na VM Windows.
"""
import hashlib
import time
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from app.main import create_app
from app.routers import executable as executable_router
from app.services import executable as svc
from tests.conftest import make_settings, register


@pytest.fixture()
def client(tmp_path):
    app = create_app(make_settings(tmp_path))
    # Simula a integração do coordenador: o stub 501 do builder sai e a
    # rota real (mesmo caminho) assume.
    app.router.routes = [
        r for r in app.router.routes
        if not (getattr(r, "path", "") ==
                "/api/v1/builder/projects/{project_id}/build-executable"
                and "POST" in getattr(r, "methods", set()))]
    app.include_router(executable_router.router)
    with TestClient(app) as c:
        yield c
    executable_router.BUILDER_OVERRIDE = None


@pytest.fixture()
def owner(client):
    register(client)
    return client


def make_project(client, name="Meu Jogo Legal", files=None):
    resp = client.post("/api/v1/projects", json={"name": name})
    assert resp.status_code == 201, resp.text
    project_id = resp.json()["project"]["id"]
    for path, content in (files or {
            "index.html": "<html><body><h1>Oi</h1></body></html>",
            "style.css": "body{color:red}",
            "js/app.js": "console.log(1)"}).items():
        resp = client.put(f"/api/v1/projects/{project_id}/files",
                          json={"path": path, "content": content})
        assert resp.status_code == 200, resp.text
    return project_id


def wait_job(client, job_id, timeout=15):
    deadline = time.time() + timeout
    while time.time() < deadline:
        resp = client.get(f"/api/v1/builder/executable-jobs/{job_id}")
        assert resp.status_code == 200, resp.text
        job = resp.json()
        if job["status"] in ("completed", "failed"):
            return job
        time.sleep(0.1)
    raise AssertionError(f"job {job_id} não terminou: {job}")


def fake_builder(settings, files, app_name, platform_name, work_dir, progress):
    progress(35, "Compilando (dublê de teste)")
    ext = "exe" if platform_name == "windows" else "apk"
    artifact = work_dir / f"{svc.file_stem(app_name)}.{ext}"
    artifact.write_bytes(b"MZ" + b"\x00" * 2048 + app_name.encode())
    progress(85, "Verificando (dublê de teste)")
    return artifact


# ---------------------------------------------------------------- serviço

def test_shell_compila_e_abre_sem_login():
    source = svc.render_shell("Meu Jogo")
    compile(source, "app_shell.py", "exec")  # sintaxe válida
    assert "Meu Jogo" in source
    assert "--app=" in source          # janela própria Edge
    assert "__heartbeat" in source     # encerra ao fechar a janela
    assert "127.0.0.1" in source       # só local


def test_icone_ico_e_png_validos():
    ico, png = svc.project_icon(
        [("index.html", b"<html></html>")], "Meu Jogo")
    assert ico[:4] == b"\x00\x00\x01\x00"          # cabeçalho ICO
    assert b"\x89PNG" in ico                        # PNG embutido
    assert png[:8] == b"\x89PNG\r\n\x1a\n"
    # Ícone do próprio projeto tem prioridade.
    own = b"\x00\x00\x01\x00" + b"\x00" * 100
    ico2, _ = svc.project_icon([("favicon.ico", own)], "X")
    assert ico2 == own


def test_nome_do_app_e_arquivo():
    assert svc.sanitize_app_name('Jogo: "Ação"/2026') == "Jogo Ação 2026"
    assert svc.file_stem("Jogo Ação 2026") == "Jogo-Acao-2026"
    assert svc.sanitize_app_name("") == "Meu App"


def test_ensure_entry_exige_index_ou_html_unico():
    files = svc.ensure_entry(
        [("jogo.html", b"<html><body>x</body></html>")], "Jogo")
    paths = dict(files)
    assert "index.html" in paths
    assert b"<title>Jogo</title>" in paths["index.html"]
    assert b'rel="icon"' in paths["index.html"]
    with pytest.raises(svc.BuildError):
        svc.ensure_entry([("a.html", b"x"), ("b.html", b"y")], "Jogo")
    with pytest.raises(svc.BuildError):
        svc.ensure_entry([("style.css", b"x")], "Jogo")


def test_toolchain_honesta_sem_mac():
    status = svc.toolchain_status()
    assert status["macos"]["available"] is False
    assert "PWA" in status["macos"]["reason"]
    with pytest.raises(svc.ToolchainUnavailable):
        svc.require_toolchain("macos")


def test_build_windows_com_duble_de_runner(tmp_path):
    """O comando PyInstaller é montado de verdade; o runner dublê só
    finge o compilador (escreve o .exe onde o PyInstaller escreveria)."""
    seen = {}

    def runner(command, cwd, capture_output, text, timeout, env=None):
        seen["command"] = command
        dist = Path(command[command.index("--distpath") + 1])
        name = command[command.index("--name") + 1]
        dist.mkdir(parents=True, exist_ok=True)
        (dist / f"{name}.exe").write_bytes(b"MZ" + b"\x00" * 4096)
        # site/ e shell/ícone existem de verdade no work_dir
        assert (Path(cwd) / "site" / "index.html").is_file()
        assert (Path(cwd) / "site" / "favicon.ico").is_file()
        assert (Path(cwd) / "app.ico").is_file()
        assert "Meu Jogo" in (Path(cwd) / "app_shell.py").read_text()

        class R:
            returncode = 0
            stdout = stderr = ""
        return R()

    files = svc.ensure_entry(
        [("index.html", b"<html><body>oi</body></html>")], "Meu Jogo")
    exe = svc.build_windows(files, "Meu Jogo", tmp_path, runner=runner)
    assert exe.name == "Meu-Jogo.exe" and exe.is_file()
    cmd = seen["command"]
    assert "--onefile" in cmd and "--windowed" in cmd
    assert any(a.endswith("site") for a in cmd)  # --add-data ...site


# ------------------------------------------------------------------ rotas

def test_capabilities_e_macos_501_sem_cota(owner):
    project_id = make_project(owner)
    caps = owner.get("/api/v1/builder/executable-capabilities")
    assert caps.status_code == 200, caps.text
    platforms = caps.json()["platforms"]
    assert platforms["macos"]["available"] is False
    assert caps.json()["quota"]["used_today"] == 0

    resp = owner.post(
        f"/api/v1/builder/projects/{project_id}/build-executable",
        json={"platform": "macos"})
    assert resp.status_code == 501, resp.text
    assert "macOS" in resp.json()["error"]["message"]
    caps = owner.get("/api/v1/builder/executable-capabilities").json()
    assert caps["quota"]["used_today"] == 0  # nada cobrado


def test_sem_toolchain_503_sem_cota(owner, monkeypatch):
    """Sem dublê e sem toolchain (dev Linux): 503 honesto, cota intacta."""
    monkeypatch.setattr(executable_router, "BUILDER_OVERRIDE", None)
    project_id = make_project(owner)
    resp = owner.post(
        f"/api/v1/builder/projects/{project_id}/build-executable",
        json={"platform": "windows"})
    if resp.status_code == 202:  # ambiente com toolchain real (VM)
        pytest.skip("toolchain Windows presente neste ambiente")
    assert resp.status_code == 503, resp.text
    caps = owner.get("/api/v1/builder/executable-capabilities").json()
    assert caps["quota"]["used_today"] == 0


def test_build_completo_download_e_isolamento(owner):
    executable_router.BUILDER_OVERRIDE = fake_builder
    project_id = make_project(owner)
    resp = owner.post(
        f"/api/v1/builder/projects/{project_id}/build-executable",
        json={"platform": "windows"})
    assert resp.status_code == 202, resp.text
    job = wait_job(owner, resp.json()["id"])
    assert job["status"] == "completed", job
    result = job["result"]
    assert result["filename"] == "Meu-Jogo-Legal.exe"
    assert result["builder"].startswith("dublê")  # rotulado, nunca fake real
    assert "_storage_path" not in result          # caminho interno oculto

    download = owner.get(result["download_url"])
    assert download.status_code == 200
    assert download.content[:2] == b"MZ"
    assert hashlib.sha256(download.content).hexdigest() == result["sha256"]
    assert download.headers["x-sha256"] == result["sha256"]
    assert "Meu-Jogo-Legal.exe" in download.headers["content-disposition"]

    # Histórico do projeto lista o build.
    builds = owner.get(
        f"/api/v1/builder/projects/{project_id}/executables").json()["builds"]
    assert len(builds) == 1 and builds[0]["status"] == "completed"

    # Outro usuário não vê job nem baixa.
    other = TestClient(owner.app)
    register(other, email="outro@exemplo.com", name="Outro")
    assert other.get(
        f"/api/v1/builder/executable-jobs/{job['id']}").status_code == 404
    assert other.get(result["download_url"]).status_code == 404
    assert other.post(
        f"/api/v1/builder/projects/{project_id}/build-executable",
        json={"platform": "windows"}).status_code == 404


def test_falha_de_build_reembolsa_cota(owner):
    def broken(*args):
        raise svc.BuildError("compilador explodiu (teste)")
    executable_router.BUILDER_OVERRIDE = broken
    project_id = make_project(owner)
    resp = owner.post(
        f"/api/v1/builder/projects/{project_id}/build-executable",
        json={"platform": "android"})
    assert resp.status_code == 202, resp.text
    job = wait_job(owner, resp.json()["id"])
    assert job["status"] == "failed"
    assert "reembolsada" in job["error"]
    caps = owner.get("/api/v1/builder/executable-capabilities").json()
    assert caps["quota"]["used_today"] == 0  # reserva - reembolso = 0
    # Download de build falho: 409 honesto.
    assert owner.get(
        f"/api/v1/builder/executable-jobs/{job['id']}/download"
    ).status_code == 409


def test_projeto_sem_index_422_sem_cota(owner):
    executable_router.BUILDER_OVERRIDE = fake_builder
    project_id = make_project(owner, files={
        "a.html": "<html>a</html>", "b.html": "<html>b</html>"})
    resp = owner.post(
        f"/api/v1/builder/projects/{project_id}/build-executable",
        json={"platform": "windows"})
    assert resp.status_code == 422, resp.text
    caps = owner.get("/api/v1/builder/executable-capabilities").json()
    assert caps["quota"]["used_today"] == 0


def test_download_individual_de_arquivo_e_checkpoint(owner):
    project_id = make_project(owner)
    files = owner.get(f"/api/v1/projects/{project_id}").json()["files"]
    index = next(f for f in files if f["path"] == "index.html")
    resp = owner.get(
        f"/api/v1/projects/{project_id}/files/{index['id']}/download")
    assert resp.status_code == 200, resp.text
    assert b"<h1>Oi</h1>" in resp.content
    assert 'filename="index.html"' in resp.headers["content-disposition"]

    # Upload binário também baixa individualmente (antes: só via ZIP).
    up = owner.post(
        f"/api/v1/projects/{project_id}/upload",
        files={"file": ("foto.png", b"\x89PNG\r\n\x1a\nbinario",
                        "image/png")})
    assert up.status_code == 201, up.text
    resp = owner.get(
        f"/api/v1/projects/{project_id}/files/{up.json()['file']['id']}/download")
    assert resp.status_code == 200
    assert resp.content == b"\x89PNG\r\n\x1a\nbinario"

    # Checkpoint baixa em ZIP.
    cp = owner.post(f"/api/v1/projects/{project_id}/checkpoints",
                    json={"name": "antes", "message": ""})
    assert cp.status_code == 201, cp.text
    cp_id = cp.json()["checkpoint"]["id"]
    resp = owner.get(
        f"/api/v1/projects/{project_id}/checkpoints/{cp_id}/download")
    assert resp.status_code == 200, resp.text
    assert resp.content[:2] == b"PK"

    # Isolamento: outro usuário recebe 404 em tudo.
    other = TestClient(owner.app)
    register(other, email="outro2@exemplo.com", name="Outro")
    assert other.get(
        f"/api/v1/projects/{project_id}/files/{index['id']}/download"
    ).status_code == 404
    assert other.get(
        f"/api/v1/projects/{project_id}/checkpoints/{cp_id}/download"
    ).status_code == 404
