"""Instalador Windows: endpoint de download (hash/tamanho reais),
página /baixar e estrutura do build (spec/Inno/scripts/launcher)."""
import hashlib
import importlib.util
import sys
from pathlib import Path

from fastapi.testclient import TestClient

from app.main import create_app
from tests.conftest import make_settings

ROOT = Path(__file__).resolve().parent.parent
WIN = ROOT / "infrastructure" / "windows"


def _client(tmp_path, downloads: Path):
    settings = make_settings(tmp_path, downloads_dir=downloads)
    return TestClient(create_app(settings),
                      headers={"X-Requested-With": "PandoraAstra"})


def test_download_indisponivel_honesto(tmp_path):
    with _client(tmp_path, tmp_path / "downloads") as client:
        info = client.get("/api/v1/downloads/windows").json()
        assert info["available"] is False
        assert info["sha256"] is None and info["download_url"] is None
        assert "build-installer.ps1" in info["reason"]
        assert client.get("/api/v1/downloads/windows/file").status_code == 404


def test_download_com_hash_e_tamanho_reais(tmp_path):
    downloads = tmp_path / "downloads"
    downloads.mkdir()
    payload = b"MZ-fake-setup-para-teste" * 100
    (downloads / "PandoraAstra-Setup-0.6.3.exe").write_bytes(payload)
    (downloads / "arquivo-qualquer.exe").write_bytes(b"nao-servir")
    with _client(tmp_path, downloads) as client:
        info = client.get("/api/v1/downloads/windows").json()
        assert info["available"] is True
        assert info["version"] == "0.6.3" and info["kind"] == "inno-setup-exe"
        assert info["size_bytes"] == len(payload)
        assert info["sha256"] == hashlib.sha256(payload).hexdigest()
        resp = client.get(info["download_url"])
        assert resp.status_code == 200 and resp.content == payload
        assert resp.headers["x-checksum-sha256"] == info["sha256"]
        assert "PandoraAstra-Setup-0.6.3.exe" in resp.headers["content-disposition"]
        assert client.head(info["download_url"]).status_code == 200


def test_download_zip_fallback_e_prioridade_do_setup(tmp_path):
    downloads = tmp_path / "downloads"
    downloads.mkdir()
    (downloads / "PandoraAstra-0.6.3-windows.zip").write_bytes(b"PK-zip")
    with _client(tmp_path, downloads) as client:
        info = client.get("/api/v1/downloads/windows").json()
        assert info["available"] is True and info["kind"] == "zip-install-ps1"
        assert client.get(info["download_url"]).content == b"PK-zip"


def test_pagina_baixar_publica(client):
    page = client.get("/baixar")
    assert page.status_code == 200
    assert "para Windows" in page.text and "SHA-256" in page.text
    assert client.get("/baixar.js").status_code == 200
    home = client.get("/").text
    assert 'id="nav-download-windows"' in home
    assert 'href="/baixar"' in home and "Baixar para Windows" in home


def test_estrutura_do_build_windows():
    for name in ("build-installer.ps1", "pandora-astra.spec",
                 "pandora-astra.iss", "desktop_launcher.py",
                 "install.ps1", "uninstall.ps1", "LEIA-ME-INSTALADOR.md"):
        assert (WIN / name).is_file(), name
    build = (WIN / "build-installer.ps1").read_text(encoding="utf-8")
    assert "PyInstaller" in build and "Get-FileHash" in build
    assert "release-manifest.json" in build and "/health/live" in build
    assert "ISCC" in build and "Compress-Archive" in build  # Inno ou ZIP
    spec = (WIN / "pandora-astra.spec").read_text(encoding="utf-8")
    assert "desktop_launcher.py" in spec and '"frontend"' in spec
    iss = (WIN / "pandora-astra.iss").read_text(encoding="utf-8")
    assert "PrivilegesRequired=lowest" in iss
    assert "PandoraAstra-Setup-" in iss
    # Nenhum segredo/arquivo sensível entra no pacote.
    for text in (build, spec, iss):
        assert ".env" not in text.replace(".env/data", "").replace(
            "(.env/data/.git nunca sao copiados)", "")


def test_launcher_porta_e_dados(tmp_path, monkeypatch):
    spec = importlib.util.spec_from_file_location(
        "desktop_launcher", WIN / "desktop_launcher.py")
    launcher = importlib.util.module_from_spec(spec)
    sys.modules["desktop_launcher"] = launcher
    spec.loader.exec_module(launcher)
    assert launcher.pick_port(0) > 0
    monkeypatch.setenv("LOCALAPPDATA", str(tmp_path))
    assert launcher.default_data_dir() == tmp_path / "PandoraAstra" / "data"
